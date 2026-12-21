"""Synthetic reviewer lifecycle for the loopback alert delivery check."""

from contextlib import contextmanager
from datetime import timedelta
import os
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


@contextmanager
def rehearsal(directory: Path):
    # Never select a database from the operator environment, even for cleanup.
    with patch.dict(os.environ, VERITYGRID_DATABASE_URL="sqlite:///:memory:"):
        from app import reviewers
        from app.audit import verify_audit_chain
        from app.db import Base
        from app.models import AuditRecord, Organization, PendingReviewer, utcnow

        engine = create_engine("sqlite:///:memory:")
        sessions = sessionmaker(engine)
        org = "synthetic-tenant"
        args = ["--organization", org, "--confirm-organization", org]
        status = [*args, "--cleanup-status", "--metrics-dir", str(directory)]
        snapshot = directory / "veritygrid_reviewer_cleanup.prom"
        now = utcnow()
        stale = now - timedelta(minutes=10)
        limit = reviewers.CLEANUP_LIMIT
        created = stale - reviewers.REVIEW_WINDOW - timedelta(minutes=20)

        def publish(expected, checked_at):
            with patch.object(reviewers, "utcnow", return_value=checked_at):
                try:
                    reviewers.main(status)
                except SystemExit as exc:
                    if not expected or exc.code != 3:
                        raise
                else:
                    if expected:
                        raise RuntimeError("Backlog was not reported")
            values = {
                "last_check_timestamp_seconds": int(checked_at.timestamp()),
                "expired_count": expected,
                "oldest_overdue_seconds": int((checked_at - created - reviewers.REVIEW_WINDOW).total_seconds())
                if expected else 0,
                "batch_limit": limit,
            }
            # Check the entire file, including comments, for unexpected labels or data.
            expected_text = "".join(
                f"# TYPE veritygrid_reviewer_cleanup_{key} gauge\nveritygrid_reviewer_cleanup_{key} {value}\n"
                for key, value in values.items()
            )
            if snapshot.read_bytes() != expected_text.encode("ascii"):
                raise RuntimeError("Unexpected reviewer metrics")

        def recover():
            for remaining in (1, 0):
                reviewers.main([*args, "--preview-expired"])
                reviewers.main([*args, "--expire"])
                publish(remaining, utcnow())
            with sessions() as db:
                events = db.scalars(select(AuditRecord.payload)).all()
                if (len(events) != limit + 1 or not verify_audit_chain(db, org)
                        or any(e["event"] != "reviewer_expired" or e["operator_id"] != reviewers._host_actor()
                               for e in events)):
                    raise RuntimeError("Cleanup audit mismatch")

        try:
            Base.metadata.create_all(engine)
            with sessions.begin() as db:
                db.add(Organization(id=org, name=org))
                db.flush()
                db.add_all(PendingReviewer(organization_id=org, issuer="https://fixture.invalid",
                                           subject=f"private-{i}", created_at=created)
                           for i in range(limit + 1))
            with patch.object(reviewers, "SessionLocal", sessions):
                publish(limit + 1, stale)
                previous = snapshot.read_bytes()
                with patch.object(Path, "replace", side_effect=PermissionError):
                    try:
                        reviewers.main(status)
                    except SystemExit as exc:
                        if exc.code != "Cannot publish reviewer cleanup metrics.":
                            raise
                    else:
                        raise RuntimeError("Publication failure was ignored")
                if snapshot.read_bytes() != previous:
                    raise RuntimeError("Failed publication changed the heartbeat")
                yield snapshot, recover
        finally:
            engine.dispose()
