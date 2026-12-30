from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest
from sqlalchemy import event

from app import approval_report as report
from app.models import ApprovalRequest


NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
ARGS = ["--organization", "a", "--confirm-organization", "a"]


@pytest.fixture
def store(identity_store, monkeypatch):
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    monkeypatch.setattr(report, "SessionLocal", identity_store)
    monkeypatch.setattr(report, "utcnow", lambda: NOW)
    return identity_store


def test_one_read_only_query_omits_private_fields(store, gateway_database, tmp_path, capsys):
    with store.begin() as db:
        for org, status, seconds in [
            ("a", "PENDING", -1), ("a", "PENDING", 0), ("a", "PENDING", 1),
            ("a", "PENDING", 300), ("a", "PENDING", 301), ("b", "PENDING", 90),
            ("a", "APPROVED", 60), ("a", "REJECTED", 60),
        ]:
            deadline = NOW + timedelta(seconds=seconds)
            db.add(ApprovalRequest(
                organization_id=org, agent_id="private-agent", session_id="private-session",
                status=status, tool_name="issue_refund", action_parameters={"order_id": "private-order"},
                action_fingerprint="private-fingerprint", policy_version="private-policy",
                created_at=deadline - timedelta(minutes=15), expires_at=deadline,
            ))
    statements = []

    @event.listens_for(gateway_database, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, many):
        statements.append(statement)

    report.main(ARGS + ["--metrics-dir", str(tmp_path)])
    assert len(statements) == 1 and statements[0].startswith("SELECT")
    assert all(name not in statements[0] for name in ("action_parameters", "session_id", "agent_id", "decision_comment"))
    expected = {"last_check_timestamp_seconds": int(NOW.timestamp()), "pending": 3,
                "expiring_5m": 2, "oldest_age_seconds": 899}
    assert json.loads(capsys.readouterr().out) == expected
    snapshot = (tmp_path / "veritygrid_approvals.prom").read_text()
    assert "private" not in snapshot and "{" not in snapshot
    assert [line for line in snapshot.splitlines() if not line.startswith("#")] == [
        f"veritygrid_approvals_{key} {value}" for key, value in expected.items()
    ]


def test_empty_and_failed_checks_preserve_snapshot(store, tmp_path, capsys, monkeypatch):
    directory = tmp_path / "metrics"
    directory.mkdir()
    metrics = ["--metrics-dir", str(directory)]
    report.main(ARGS + metrics)
    assert json.loads(capsys.readouterr().out) == {
        "last_check_timestamp_seconds": int(NOW.timestamp()), "pending": 0,
        "expiring_5m": 0, "oldest_age_seconds": 0,
    }
    path = directory / "veritygrid_approvals.prom"
    original = path.read_bytes()
    monkeypatch.setattr(report, "utcnow", lambda: NOW + timedelta(minutes=10))
    with pytest.raises(SystemExit, match="Cannot check approvals"):
        report.main(["--organization", "unknown", "--confirm-organization", "unknown"] + metrics)
    assert path.read_bytes() == original

    def fail(*args):
        raise PermissionError("private path")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(SystemExit, match="^Cannot publish approval metrics.$"):
        report.main(ARGS + metrics)
    assert path.read_bytes() == original and list(directory.iterdir()) == [path]
    assert not capsys.readouterr().out


def test_requires_database_and_target_confirmation(store, monkeypatch):
    with pytest.raises(SystemExit) as mismatch:
        report.main(ARGS[:-1] + ["b"])
    assert mismatch.value.code == 2
    monkeypatch.delenv("VERITYGRID_DATABASE_URL")
    with pytest.raises(SystemExit) as missing:
        report.main(ARGS)
    assert missing.value.code == 2
