"""Exercise the real credential report against a disposable in-memory database."""

import os
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@contextmanager
def rehearsal(directory: Path):
    with patch.dict(os.environ, VERITYGRID_DATABASE_URL="sqlite:///:memory:"):
        from app import credential_report
        from app.db import Base
        from app.models import Agent, CredentialGrant, Organization, utcnow

        engine = create_engine("sqlite:///:memory:")
        sessions = sessionmaker(engine)
        org = "synthetic-tenant"
        args = ["--organization", org, "--confirm-organization", org, "--metrics-dir", str(directory)]
        stale = utcnow() - timedelta(minutes=10)
        snapshot = directory / "veritygrid_credentials.prom"

        def recover():
            # Change only the synthetic grant deadlines, then run a fresh check.
            with sessions.begin() as db:
                for agent_id in ("expired", "expiring"):
                    db.get(CredentialGrant, agent_id).expires_at = utcnow() + timedelta(days=2)
            credential_report.main(args)

        try:
            Base.metadata.create_all(engine)
            with sessions.begin() as db:
                db.add(Organization(id=org, name=org))
                db.flush()
                for name, hours in (("expired", -1), ("expiring", 1)):
                    db.add(Agent(id=name, name=name, organization_id=org, credential_hash="fixture"))
                    db.flush()
                    db.add(CredentialGrant(agent_id=name, scopes=["simulate"],
                                           expires_at=stale + timedelta(hours=hours)))
            with patch.object(credential_report, "SessionLocal", sessions):
                with patch.object(credential_report, "utcnow", return_value=stale):
                    try:
                        credential_report.main(args)
                    except SystemExit as exc:
                        if exc.code != 3:
                            raise
                    else:
                        raise RuntimeError("Expected a credential expiration warning")
                yield snapshot, recover
        finally:
            engine.dispose()
