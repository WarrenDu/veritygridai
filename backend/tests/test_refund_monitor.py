import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from app import refund_monitor as monitor
from app.db import Base, create_database_engine
from app.downstream import DownstreamUnavailable
from app.models import DownstreamRefund, ExecutionIntent, StripeTestEvent
from app.stripe_test_refunds import StripeTestRefundAdapter


NOW = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = create_database_engine(f"sqlite:///{(tmp_path / 'monitor.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(monitor, "SessionLocal", factory)
    monkeypatch.setattr(monitor, "utcnow", lambda: NOW)
    for name in ("OPERATOR_IDENTITIES", "SANDBOX_LEDGER_ID", "SANDBOX_TOKEN", "STRIPE_TEST_KEY", "STRIPE_TEST_CHARGE"):
        monkeypatch.delenv("VERITYGRID_" + name, raising=False)
    monkeypatch.setattr(httpx, "request", lambda *_args, **_kwargs: pytest.fail("Unexpected HTTP call"))
    try:
        yield factory
    finally:
        engine.dispose()


def event(name, hours=1, charge="ch_a"):
    return StripeTestEvent(
        event_id=name, event_type="refund.failed", charge_id=charge, operation_id=str(uuid4()),
        receipt_id="re_test", amount_cents=1, received_at=NOW - timedelta(hours=hours),
    )


def test_status_is_read_only_bounded_and_scoped_to_the_demo(sessions, capsys):
    with sessions.begin() as db:
        db.add(ExecutionIntent(organization_id="other", idempotency_key="key", agent_id="agent", action_hash="hash"))
        db.flush()
        db.add(DownstreamRefund(
            organization_id="other", idempotency_key="key", agent_id="agent", adapter_id="stripe-test:ch_a",
            order_id="ORDER-1024", amount="1.00", decision_id="other", reserved_at=NOW - timedelta(days=3),
        ))
        done = event("evt_done", 72)
        done.processed_at = NOW
        db.add_all([done, event("evt_old", 24), event("evt_fresh", 2, "ch_b")])
    assert monitor.main(["--status", "--limit", "1"]) == 2
    summary = json.loads(capsys.readouterr().out)
    assert summary["holds"] == 0 and summary["events"] == summary["due"] == 2
    assert summary["needs_review"] == 1 and summary["checked"] == []
    assert len(summary["oldest"]) == 1
    assert summary["oldest"][0]["id"] == "evt_old" and summary["oldest"][0]["age_seconds"] == 86400
    assert summary["oldest"][0]["review_action"] == "VERIFY_STRIPE_EVENT"
    assert monitor.main(["--review-after-hours", "25"]) == 0
    pending = json.loads(capsys.readouterr().out)
    assert pending["status"] == "PENDING"
    assert all(item["review_action"] is None for item in pending["oldest"])
    with sessions() as db:
        assert all(row.monitor_attempts == 0 for row in db.query(StripeTestEvent))


def test_review_routes_overdue_holds_without_disclosing_adapter_identifiers(sessions):
    routes = {
        "stripe-test:ch_private": "CHECK_STRIPE_OPERATION",
        "local-sandbox:private": "CHECK_SANDBOX_LEDGER",
        "unknown:private": "IDENTIFY_ADAPTER",
    }
    with sessions.begin() as db:
        for index, adapter in enumerate(routes):
            key = str(index)
            db.add(ExecutionIntent(organization_id="demo-org", idempotency_key=key, agent_id="agent", action_hash="hash"))
            db.flush()
            db.add(DownstreamRefund(
                id=key, organization_id="demo-org", idempotency_key=key, agent_id="agent", adapter_id=adapter,
                order_id="ORDER-1024", amount="1.00", decision_id=key, reserved_at=NOW - timedelta(hours=24),
            ))
    summary = monitor.report(None, limit=10, review_hours=24)
    assert summary["needs_review"] == 3
    assert [item["review_action"] for item in summary["oldest"]] == list(routes.values())
    assert "private" not in json.dumps(summary)


def test_pass_keeps_unmatched_and_unavailable_events_open_and_makes_progress(sessions, monkeypatch):
    adapter = StripeTestRefundAdapter("sk_test_fixture", "ch_a")
    probe = event("evt_probe", 2)
    probe.operation_id = adapter.failure_probe_operation
    with sessions.begin() as db:
        db.add_all([event("evt_other", 48, "ch_b"), event("evt_unmatched", 24), probe, event("evt_new")])
    assert monitor.run_pass(adapter, limit=1) == [{"kind": "event", "id": "evt_unmatched", "outcome": "PENDING"}]

    def unavailable(_):
        raise DownstreamUnavailable("sensitive provider error")

    monkeypatch.setattr(adapter, "check_failure_probe", unavailable)
    assert monitor.run_pass(adapter, limit=10) == [
        {"kind": "event", "id": "evt_probe", "outcome": "UNCONFIRMED"},
        {"kind": "event", "id": "evt_new", "outcome": "PENDING"},
    ]
    assert monitor.run_pass(adapter, limit=10) == []
    with sessions() as db:
        assert db.get(StripeTestEvent, "evt_other").monitor_attempts == 0
        assert db.get(StripeTestEvent, "evt_probe").processed_at is None
    monkeypatch.setattr(monitor, "utcnow", lambda: NOW + timedelta(minutes=5))
    monkeypatch.setattr(adapter, "check_failure_probe", lambda _: None)
    results = monitor.run_pass(adapter, limit=10)
    assert {row["id"] for row in results if row["outcome"] == "PROBE_CONFIRMED"} == {"evt_probe"}
    assert monitor.report(adapter.adapter_id, limit=10, review_hours=24)["events"] == 2


def test_schedule_survives_interrupted_claim_and_concurrent_workers(sessions, monkeypatch):
    with sessions.begin() as db:
        db.add(event("evt_once"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: monitor._claim("stripe-test:ch_a", NOW), range(2)))
    assert claims.count(("event", "evt_once")) == 1 and claims.count(None) == 1
    now = NOW
    monkeypatch.setattr(monitor, "utcnow", lambda: now)
    for delay in (5, 10, 20, 40, 60, 60):
        now += timedelta(minutes=delay)
        assert monitor._claim("stripe-test:ch_a", now - timedelta(seconds=1)) is None
        assert monitor._claim("stripe-test:ch_a", now) == ("event", "evt_once")


def test_watch_emits_reports_and_stops_without_more_checks(sessions, monkeypatch, capsys):
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_KEY", "sk_test_fixture")
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_CHARGE", "ch_a")
    with sessions.begin() as db:
        db.add(event("evt_unmatched"))
    sleeps = []

    def stop(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(monitor.time, "sleep", stop)
    assert monitor.main(["--watch", "stripe-test"]) == 0
    first, second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert sleeps == [60, 60]
    assert len(first["checked"]) == 1 and second["checked"] == []
    assert second["oldest"][0]["attempts"] == 1


def test_worker_metrics_cover_previous_charges_and_clear_after_resolution(sessions, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_KEY", "sk_test_fixture")
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_CHARGE", "ch_a")
    with sessions.begin() as db:
        db.add(event("evt_private", 25, "ch_old"))
    args = ["--run-once", "stripe-test", "--metrics-dir", str(tmp_path)]
    assert monitor.main(args) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "CLEAR"
    path = tmp_path / "veritygrid_refund.prom"
    content = path.read_text()
    assert "private" not in content and "ch_old" not in content and "fixture" not in content
    assert [line for line in content.splitlines() if not line.startswith("#")] == [
        f"veritygrid_refund_last_completed_timestamp_seconds {int(NOW.timestamp())}",
        "veritygrid_refund_pending_holds 0",
        "veritygrid_refund_pending_events 1",
        "veritygrid_refund_due 1",
        "veritygrid_refund_needs_review 1",
    ]
    with sessions.begin() as db:
        db.get(StripeTestEvent, "evt_private").processed_at = NOW
    assert monitor.main(args) == 0
    assert "veritygrid_refund_needs_review 0" in path.read_text()


def test_failed_publication_preserves_last_heartbeat(sessions, monkeypatch, tmp_path):
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_KEY", "sk_test_fixture")
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_CHARGE", "ch_a")
    directory = tmp_path / "metrics"
    directory.mkdir()
    path = directory / "veritygrid_refund.prom"
    path.write_text("previous snapshot")
    with pytest.raises(SystemExit):
        monitor.main(["--status", "--metrics-dir", str(directory)])

    def fail_replace(*args):
        raise PermissionError

    monkeypatch.setattr(monitor.Path, "replace", fail_replace)
    assert monitor.main(["--run-once", "stripe-test", "--metrics-dir", str(directory)]) == 1
    assert list(directory.iterdir()) == [path]
    assert path.read_text() == "previous snapshot"


def test_monitor_refuses_bad_configuration(sessions, monkeypatch):
    assert monitor.main(["--run-once", "sandbox"]) == 1
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_KEY", "sk_live_fixture")
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_CHARGE", "ch_a")
    assert monitor.main(["--run-once", "stripe-test"]) == 1
    with pytest.raises(SystemExit):
        monitor.main(["--limit", "0"])
    monkeypatch.setenv("VERITYGRID_OPERATOR_IDENTITIES", "[]")
    assert monitor.main(["--status"]) == 1
