"""Review pending Stripe test events and verify one against a fresh provider receipt."""

import argparse
import os
import sys
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .db import SessionLocal, write_transaction
from .downstream import DownstreamUnavailable
from .environment import SyntheticRefundEnvironment
from .gateway import Gateway
from .models import ExecutionRecord, StripeTestEvent, utcnow
from .stripe_test_refunds import StripeTestRefundAdapter


def process_event(db: Session, event_id: str, adapter: StripeTestRefundAdapter) -> str:
    with db.begin():
        event = db.get(StripeTestEvent, event_id)
        if event is None or adapter.adapter_id != f"stripe-test:{event.charge_id}":
            raise ValueError("Unknown event for this test charge")
        if event.outcome is not None:
            return event.outcome
        operation, receipt, cents = event.operation_id, event.receipt_id, event.amount_cents
        probe = operation == adapter.failure_probe_operation
        if not probe:
            binding = ExecutionRecord.result["receipt"]
            records = db.scalars(select(ExecutionRecord).where(
                ExecutionRecord.organization_id == "demo-org",
                ExecutionRecord.tool_name == "issue_refund",
                binding["adapter_id"].as_string() == adapter.adapter_id,
                binding["operation_id"].as_string() == operation,
                binding["receipt_id"].as_string() == receipt,
            ).limit(2)).all()
            if len(records) != 1:
                return "PENDING"
            original = records[0].result["tool_result"]
            if original["order_id"] != "ORDER-1024" or Decimal(original["amount"]) * 100 != cents:
                return "PENDING"
            execution_id = records[0].id

    # Never use a webhook's status as proof. These paths only read from Stripe.
    if probe:
        if cents != 1:
            return "PENDING"
        adapter.check_failure_probe(receipt)
        outcome = "PROBE_CONFIRMED"
    else:
        gateway = Gateway(db, SyntheticRefundEnvironment(), downstream=adapter)
        result = gateway.reconcile_posted_refund(
            "demo-org", execution_id, "stripe-test-worker", f"Verify signed Stripe test event {event_id}",
        )
        if result is None or result.get("reconciliation_status") not in ("CORRECTED", "ALREADY_FAILED"):
            return "PENDING"
        outcome = "FAILURE_RECORDED"

    # If interrupted after the ledger commit, a retry observes ALREADY_FAILED.
    db.expire_all()
    with write_transaction(db):
        current = db.get(StripeTestEvent, event_id)
        if current.outcome is None:
            current.outcome = outcome
            current.processed_at = utcnow()
        return current.outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pending", action="store_true", help="List pending event IDs without contacting Stripe")
    mode.add_argument("--process", metavar="EVENT_ID", help="Verify a signed notification using Stripe test reads")
    args = parser.parse_args(argv)
    if os.getenv("VERITYGRID_OPERATOR_IDENTITIES"):
        print("Stripe test events require local demo mode", file=sys.stderr)
        return 1
    try:
        with SessionLocal() as db:
            if args.pending:
                for event_id in db.scalars(select(StripeTestEvent.event_id).where(
                    StripeTestEvent.processed_at.is_(None),
                ).order_by(StripeTestEvent.received_at)):
                    print(event_id)
                return 0
            adapter = StripeTestRefundAdapter(
                os.getenv("VERITYGRID_STRIPE_TEST_KEY", ""), os.getenv("VERITYGRID_STRIPE_TEST_CHARGE", ""),
            )
            outcome = process_event(db, args.process, adapter)
            print(outcome)
            return 2 if outcome == "PENDING" else 0
    except (ValueError, DownstreamUnavailable) as error:
        print(error, file=sys.stderr)
    except SQLAlchemyError:
        print("Could not access the Stripe test event ledger", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
