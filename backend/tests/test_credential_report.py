from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest
from sqlalchemy import event

from app import credential_report as report
from app.models import Agent, CredentialGrant


NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
ARGS = ["--organization", "a", "--confirm-organization", "a"]


@pytest.fixture
def store(identity_store, monkeypatch):
    monkeypatch.setattr(report, "SessionLocal", identity_store)
    monkeypatch.setattr(report, "utcnow", lambda: NOW)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    return identity_store


def add_agent(db, name, seconds=None, *, organization="a", active=True, disabled_at=None):
    db.add(Agent(id=name, name=name, organization_id=organization, credential_hash="private-hash",
                 active=active, disabled_at=disabled_at))
    db.flush()
    if seconds is not None:
        db.add(CredentialGrant(agent_id=name, scopes=["simulate"], expires_at=NOW + timedelta(seconds=seconds)))


def test_report_counts_active_agents_in_one_read_only_query(store, gateway_database, capsys, tmp_path):
    with store.begin() as db:
        for name, seconds in [("past", -1), ("now", 0), ("soon", 1), ("tomorrow", 86400), ("later", 86401)]:
            add_agent(db, name, seconds)
        add_agent(db, "legacy")
        add_agent(db, "inactive", -1, active=False)
        add_agent(db, "disabled", 1, disabled_at=NOW)
        add_agent(db, "other", -1, organization="b")
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(gateway_database, "before_cursor_execute", capture)
    try:
        with pytest.raises(SystemExit) as result:
            report.main(ARGS + ["--metrics-dir", str(tmp_path)])
    finally:
        event.remove(gateway_database, "before_cursor_execute", capture)
    assert result.value.code == 3
    assert len(statements) == 1 and statements[0].startswith("SELECT")
    assert "credential_hash" not in statements[0]
    expected = {"last_check_timestamp_seconds": int(NOW.timestamp()), "active_agents": 6,
                "expired": 2, "expiring_24h": 2, "legacy": 1}
    assert json.loads(capsys.readouterr().out) == expected
    snapshot = (tmp_path / "veritygrid_credentials.prom").read_text()
    assert snapshot == "".join(
        f"# HELP veritygrid_credentials_{key} {report.METRIC_DESCRIPTIONS[key]}\n"
        f"# TYPE veritygrid_credentials_{key} gauge\nveritygrid_credentials_{key} {value}\n"
        for key, value in expected.items()
    )


@pytest.mark.parametrize(("seconds", "exit_code"), [(None, 0), (86401, 0), (86400, 3), (0, 3)])
def test_report_exit_code_without_metrics(store, capsys, seconds, exit_code):
    with store.begin() as db:
        add_agent(db, "agent", seconds)
    if exit_code:
        with pytest.raises(SystemExit) as result:
            report.main(ARGS)
        assert result.value.code == exit_code
    else:
        report.main(ARGS)
    assert json.loads(capsys.readouterr().out)["active_agents"] == 1


def test_empty_organization_and_failed_checks_preserve_last_snapshot(store, tmp_path, capsys, monkeypatch):
    metrics = ["--metrics-dir", str(tmp_path)]
    report.main(ARGS + metrics)
    assert json.loads(capsys.readouterr().out)["active_agents"] == 0
    path = tmp_path / "veritygrid_credentials.prom"
    snapshot = path.read_bytes()
    monkeypatch.setattr(report, "utcnow", lambda: NOW + timedelta(hours=1))
    with pytest.raises(SystemExit, match="Cannot check credentials"):
        report.main(["--organization", "missing", "--confirm-organization", "missing"] + metrics)
    assert path.read_bytes() == snapshot

    def fail_replace(*args):
        raise PermissionError("private path")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(SystemExit, match="Cannot publish credential metrics"):
        report.main(ARGS + metrics)
    assert not capsys.readouterr().out
    assert path.read_bytes() == snapshot
    assert not list(tmp_path.glob("tmp*"))


def test_report_requires_explicit_database_and_matching_target(store, monkeypatch):
    with pytest.raises(SystemExit) as mismatch:
        report.main([*ARGS[:-1], "b"])
    assert mismatch.value.code == 2
    monkeypatch.delenv("VERITYGRID_DATABASE_URL")
    with pytest.raises(SystemExit) as missing:
        report.main(ARGS)
    assert missing.value.code == 2
