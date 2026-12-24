"""Report active agent credential expiration for one organization on a trusted host."""

import argparse
from datetime import timedelta
import json
import os
from pathlib import Path

from sqlalchemy import and_, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .db import SessionLocal
from .models import Agent, CredentialGrant, Organization, utcnow
from .textfile_metrics import publish_gauges


METRIC_DESCRIPTIONS = {
    "last_check_timestamp_seconds": "Unix timestamp of the last successful credential check.",
    "active_agents": "Active agents in the checked organization.",
    "expired": "Active agents whose credentials have expired.",
    "expiring_24h": "Active agents whose credentials expire in the next 24 hours.",
    "legacy": "Active agents without a stored credential grant.",
}


def credential_report(db: Session, organization_id: str) -> dict[str, int]:
    now = utcnow()
    expiry = CredentialGrant.expires_at
    # Start with the organization so a missing tenant cannot look like a healthy empty one.
    query = (
        select(
            func.count(Agent.id).label("active_agents"),
            func.count(Agent.id).filter(expiry <= now).label("expired"),
            func.count(Agent.id).filter(expiry > now, expiry <= now + timedelta(hours=24)).label("expiring_24h"),
            func.count(Agent.id).filter(CredentialGrant.agent_id.is_(None)).label("legacy"),
        )
        .select_from(Organization)
        .outerjoin(Agent, and_(Agent.organization_id == Organization.id,
                               Agent.active.is_(True), Agent.disabled_at.is_(None)))
        .outerjoin(CredentialGrant, CredentialGrant.agent_id == Agent.id)
        .where(Organization.id == organization_id)
        .group_by(Organization.id)
    )
    counts = db.execute(query).mappings().one()
    return {"last_check_timestamp_seconds": int(now.timestamp()), **counts}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--confirm-organization", required=True)
    parser.add_argument("--metrics-dir", type=Path, help="Existing node exporter directory for this organization")
    args = parser.parse_args(argv)
    if not os.getenv("VERITYGRID_DATABASE_URL") or not args.organization.strip() or (
        args.organization != args.confirm_organization
    ):
        parser.error("Set an explicit database URL and confirm the target organization.")
    try:
        with SessionLocal() as db:
            report = credential_report(db, args.organization)
    except SQLAlchemyError:
        raise SystemExit("Cannot check credentials. Check the organization, database and migrations.") from None
    if args.metrics_dir:
        try:
            publish_gauges(args.metrics_dir, "veritygrid_credentials", report, descriptions=METRIC_DESCRIPTIONS)
        except OSError:
            raise SystemExit("Cannot publish credential metrics.") from None
    print(json.dumps(report))
    if report["expired"] or report["expiring_24h"]:
        raise SystemExit(3)


if __name__ == "__main__":
    main()
