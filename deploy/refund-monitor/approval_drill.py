"""Exercise pending approval alerts on an isolated SQLite database."""

from contextlib import contextmanager
from datetime import timedelta
import os
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@contextmanager
def rehearsal(directory: Path):
    with patch.dict(os.environ, VERITYGRID_DATABASE_URL="sqlite:///:memory:", VERITYGRID_MODE="development"):
        from app import approval_report
        from app.db import Base
        from app.models import ApprovalRequest, Organization, utcnow

        engine = create_engine("sqlite:///:memory:")
        sessions = sessionmaker(engine)
        org = "synthetic-tenant"
        args = ["--organization", org, "--confirm-organization", org, "--metrics-dir", str(directory)]
        stale = utcnow() - timedelta(minutes=4)

        def recover():
            with sessions.begin() as db:
                db.get(ApprovalRequest, "fixture").status = "REJECTED"
            approval_report.main(args)

        try:
            Base.metadata.create_all(engine)
            with sessions.begin() as db:
                db.add(Organization(id=org, name=org))
                db.add(ApprovalRequest(
                    id="fixture", organization_id=org, agent_id="agent", session_id="session",
                    tool_name="issue_refund", action_parameters={}, action_fingerprint="fixture",
                    policy_version="v1", created_at=stale - timedelta(minutes=10),
                    expires_at=stale + timedelta(minutes=5),
                ))
            with patch.object(approval_report, "SessionLocal", sessions):
                with patch.object(approval_report, "utcnow", return_value=stale):
                    approval_report.main(args)
                yield directory / "veritygrid_approvals.prom", recover
        finally:
            engine.dispose()
