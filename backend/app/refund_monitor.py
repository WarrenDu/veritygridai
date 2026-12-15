"""Report unresolved demo refunds and run bounded, lookup-only reconciliation passes."""

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import case, func, literal, select, union_all
from sqlalchemy.exc import SQLAlchemyError

from .db import SessionLocal, write_transaction
from .downstream import DownstreamUnavailable, RefundAdapter
from .environment import SyntheticRefundEnvironment
from .gateway import Gateway
from .models import DownstreamRefund, StripeTestEvent, utcnow
from .process_stripe_events import process_event
from .sandbox_adapter import configured_sandbox
from .stripe_test_refunds import StripeTestRefundAdapter


def _open_items(adapter_id: str | None):
    hold, event = DownstreamRefund, StripeTestEvent
    holds = select(
        literal("hold").label("kind"), hold.id.label("item_id"), hold.reserved_at.label("opened"),
        hold.monitor_attempts.label("attempts"), func.coalesce(hold.next_check_at, hold.reserved_at).label("due"),
        case(
            (hold.adapter_id.startswith("stripe-test:"), "CHECK_STRIPE_OPERATION"),
            (hold.adapter_id.startswith("local-sandbox:"), "CHECK_SANDBOX_LEDGER"),
            else_="IDENTIFY_ADAPTER",
        ).label("review_action"),
    ).where(hold.organization_id == "demo-org")
    events = select(
        literal("event"), event.event_id, event.received_at, event.monitor_attempts,
        func.coalesce(event.next_check_at, event.received_at),
        literal("VERIFY_STRIPE_EVENT"),
    ).where(event.processed_at.is_(None))
    if adapter_id is not None:
        holds = holds.where(hold.adapter_id == adapter_id)
        events = events.where(literal("stripe-test:") + event.charge_id == adapter_id)
    return union_all(holds, events).subquery()


def _utc(value: datetime) -> datetime:
    # SQLite returns naive UTC values. PostgreSQL preserves the timezone.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def report(adapter_id: str | None, *, limit: int, review_hours: int) -> dict:
    now = utcnow()
    cutoff = now - timedelta(hours=review_hours)
    items = _open_items(adapter_id)
    columns = items.c
    review = case((columns.opened <= cutoff, columns.review_action))
    with SessionLocal() as db:
        # Use one snapshot so concurrent completions cannot contradict the totals.
        oldest = db.execute(select(
            items, review.label("action"), func.count().over().label("pending"),
            func.count().filter(columns.kind == "hold").over().label("holds"),
            func.count().filter(columns.due <= now).over().label("ready"),
            func.count().filter(columns.opened <= cutoff).over().label("overdue"),
        ).order_by(columns.opened, columns.kind, columns.item_id).limit(limit)).all()
    pending = holds = due = overdue = 0
    if oldest:
        first = oldest[0]
        pending, holds, due, overdue = first.pending, first.holds, first.ready, first.overdue
    return {
        "as_of": now.isoformat(), "status": "REVIEW" if overdue else "PENDING" if pending else "CLEAR",
        "holds": holds, "events": pending - holds, "due": due, "review_after_hours": review_hours,
        "needs_review": overdue,
        "oldest": [{
            "kind": row.kind, "id": row.item_id, "age_seconds": max(0, int((now - _utc(row.opened)).total_seconds())),
            "review_action": row.action,
            "attempts": row.attempts, "due_at": _utc(row.due).isoformat(),
        } for row in oldest],
    }


def _claim(adapter_id: str, cutoff: datetime) -> tuple[str, str] | None:
    items = _open_items(adapter_id)
    with SessionLocal() as db, write_transaction(db):
        row = db.execute(select(items).where(items.c.due <= cutoff).order_by(
            items.c.due, items.c.kind, items.c.item_id,
        ).limit(1)).first()
        if row is None:
            return None
        item = db.get(DownstreamRefund if row.kind == "hold" else StripeTestEvent, row.item_id)
        # Reserve the next retry before any network I/O. A crash only postpones
        # the next lookup, and a permanently missing item cannot monopolize a pass.
        delay = min(60, 5 * 2 ** min(row.attempts, 4))
        item.next_check_at = utcnow() + timedelta(minutes=delay)
        item.monitor_attempts += 1
        return row.kind, row.item_id


def run_pass(adapter: RefundAdapter, *, limit: int) -> list[dict]:
    cutoff = utcnow()
    results = []
    for _ in range(limit):
        claim = _claim(adapter.adapter_id, cutoff)
        if claim is None:
            break
        kind, item_id = claim
        with SessionLocal() as db:
            if kind == "hold":
                gateway = Gateway(db, SyntheticRefundEnvironment(), downstream=adapter)
                result = gateway.recover_downstream_refund(
                    "demo-org", item_id, "reconcile", "refund-monitor", "Scheduled refund outcome lookup",
                )
                outcome = result["execution_status"] if result else "ALREADY_RESOLVED"
            elif isinstance(adapter, StripeTestRefundAdapter):
                try:
                    outcome = process_event(db, item_id, adapter)
                except (DownstreamUnavailable, TimeoutError):
                    outcome = "UNCONFIRMED"
            else:
                raise ValueError("A Stripe test event requires a Stripe test adapter")
        results.append({"kind": kind, "id": item_id, "outcome": outcome})
    return results


def _adapter(name: str) -> RefundAdapter:
    if name == "stripe-test":
        return StripeTestRefundAdapter(
            os.getenv("VERITYGRID_STRIPE_TEST_KEY", ""), os.getenv("VERITYGRID_STRIPE_TEST_CHARGE", ""),
        )
    adapter = configured_sandbox()
    if adapter is None:
        raise ValueError("Configure the local sandbox ledger and token first")
    return adapter


def publish_metrics(directory: Path, summary: dict) -> None:
    """Publish a complete demo-wide snapshot for the node exporter textfile collector."""
    values = {
        "last_completed_timestamp_seconds": int(utcnow().timestamp()),
        "pending_holds": summary["holds"],
        "pending_events": summary["events"],
        "due": summary["due"],
        "needs_review": summary["needs_review"],
    }
    stream = tempfile.NamedTemporaryFile(dir=directory, delete=False, mode="w", encoding="ascii", newline="\n")
    temporary = Path(stream.name)
    try:
        with stream:
            for name, value in values.items():
                stream.write(f"# TYPE veritygrid_refund_{name} gauge\nveritygrid_refund_{name} {value}\n")
        temporary.chmod(0o644)
        temporary.replace(directory / "veritygrid_refund.prom")
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--status", action="store_true", help="Report all demo items without provider calls (default)")
    modes.add_argument("--run-once", choices=("sandbox", "stripe-test"), help="Check due items for one adapter")
    modes.add_argument("--watch", choices=("sandbox", "stripe-test"), help="Wait one minute between passes")
    parser.add_argument("--metrics-dir", type=Path, help="Publish demo-wide node exporter metrics after a worker pass")
    parser.add_argument("--limit", type=int, default=20, help="Maximum lookups and sample size per pass (1-100)")
    parser.add_argument("--review-after-hours", type=int, default=24, help="Flag items this old for review")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 100 or not 1 <= args.review_after_hours <= 8760:
        parser.error("Use a limit of 1-100 and a review age of 1-8760 hours")
    if os.getenv("VERITYGRID_OPERATOR_IDENTITIES"):
        print("Refund monitoring requires local demo mode", file=sys.stderr)
        return 1
    mode = args.run_once or args.watch
    if args.metrics_dir and not mode:
        parser.error("--metrics-dir requires --run-once or --watch")
    try:
        adapter = _adapter(mode) if mode else None
        while True:
            checked = run_pass(adapter, limit=args.limit) if adapter else []
            summary = report(
                adapter.adapter_id if adapter else None, limit=args.limit, review_hours=args.review_after_hours,
            )
            if args.metrics_dir:
                # Include abandoned ledgers and charges even when the active adapter is clear.
                overall = report(None, limit=1, review_hours=args.review_after_hours)
                try:
                    publish_metrics(args.metrics_dir, overall)
                except OSError:
                    print("Cannot publish refund monitor metrics", file=sys.stderr)
                    return 1
            print(json.dumps({"scope": mode or "demo-org", "checked": checked, **summary}), flush=True)
            if not args.watch:
                return 2 if summary["needs_review"] else 0
            time.sleep(60)
    except KeyboardInterrupt:
        return 0
    except ValueError as error:
        print(error, file=sys.stderr)
    except SQLAlchemyError:
        print("Cannot access the refund monitor database. Check configuration and schema version.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
