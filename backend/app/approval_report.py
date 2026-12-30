"""Report one organization's actionable approval queue on a trusted host."""

import argparse
from datetime import timedelta, timezone
import json
import os
from pathlib import Path

from sqlalchemy import and_, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .db import SessionLocal
from .models import ApprovalRequest, Organization, utcnow
from .textfile_metrics import publish_gauges


DESCRIPTIONS = {
    "last_check_timestamp_seconds": "Unix timestamp of the last successful approval check.",
    "pending": "Unexpired requests awaiting a reviewer.",
    "expiring_5m": "Pending requests expiring within five minutes.",
    "oldest_age_seconds": "Age of the oldest pending request, or zero for an empty queue.",
}


def approval_report(db: Session, organization_id: str) -> dict[str, int]:
    now = utcnow()
    # Keep the organization row even when no request qualifies. Unknown tenants fail .one().
    pending, expiring, oldest = db.execute(
        select(
            func.count(ApprovalRequest.id),
            func.count(ApprovalRequest.id).filter(ApprovalRequest.expires_at <= now + timedelta(minutes=5)),
            func.min(ApprovalRequest.created_at),
        )
        .select_from(Organization)
        .outerjoin(ApprovalRequest, and_(
            ApprovalRequest.organization_id == Organization.id,
            ApprovalRequest.status == "PENDING",
            ApprovalRequest.expires_at > now,
        ))
        .where(Organization.id == organization_id)
        .group_by(Organization.id)
    ).one()
    if oldest is not None and oldest.tzinfo is None:
        oldest = oldest.replace(tzinfo=timezone.utc)
    return {
        "last_check_timestamp_seconds": int(now.timestamp()),
        "pending": pending,
        "expiring_5m": expiring,
        "oldest_age_seconds": max(0, int((now - oldest).total_seconds())) if oldest else 0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--confirm-organization", required=True)
    parser.add_argument("--metrics-dir", type=Path, help="Dedicated node exporter directory for this organization")
    args = parser.parse_args(argv)
    if (not os.getenv("VERITYGRID_DATABASE_URL") or not args.organization.strip()
            or args.organization != args.confirm_organization):
        parser.error("Set an explicit database URL and confirm the target organization.")
    try:
        with SessionLocal() as db:
            report = approval_report(db, args.organization)
    except SQLAlchemyError:
        raise SystemExit("Cannot check approvals. Check the organization, database and migrations.") from None
    if args.metrics_dir:
        try:
            publish_gauges(args.metrics_dir, "veritygrid_approvals", report, descriptions=DESCRIPTIONS)
        except OSError:
            raise SystemExit("Cannot publish approval metrics.") from None
    print(json.dumps(report))


if __name__ == "__main__":
    main()
