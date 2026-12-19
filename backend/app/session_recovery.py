"""Trusted-host emergency revocation of human browser sessions. Preview by default."""
import argparse
from os import getenv

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError

from .audit import append_audit
from .db import SessionLocal, write_transaction
from .models import OperatorSession, Organization, SessionGeneration, utcnow


def recover(db, *, organization_id: str | None, apply: bool) -> tuple[int, int]:
    """None explicitly selects every organization, including those with pending logins only."""
    with write_transaction(db):
        query = select(Organization.id).order_by(Organization.id)
        if organization_id is not None:
            query = query.where(Organization.id == organization_id)
        targets = db.scalars(query).all()
        if not targets:
            raise ValueError("No matching organization")
        now = utcnow()
        total = 0
        for org in targets:
            criteria = (OperatorSession.organization_id == org, OperatorSession.revoked_at.is_(None))
            count = db.scalar(select(func.count()).select_from(OperatorSession).where(*criteria))
            total += count
            if not apply:
                continue
            generation = db.get(SessionGeneration, org, populate_existing=True)
            if generation is None:
                db.add(SessionGeneration(organization_id=org, generation=1))
            else:
                generation.generation += 1
            db.execute(update(OperatorSession).where(*criteria).values(revoked_at=now))
            append_audit(db, org, {
                "event": "emergency_session_revocation",
                "scope": "deployment" if organization_id is None else "organization",
                "revoked_count": count,
            }, operator_id="system:session-recovery")
        return len(targets), total


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--organization")
    scope.add_argument("--all-organizations", action="store_true")
    parser.add_argument("--confirm-revoke", help="Repeat org/<ID> or enter all-organizations to apply")
    args = parser.parse_args(argv)
    if not getenv("VERITYGRID_DATABASE_URL"):
        parser.error("Set VERITYGRID_DATABASE_URL explicitly on the trusted host.")
    if not args.all_organizations and not args.organization.strip():
        parser.error("An organization ID is required.")
    expected = "all-organizations" if args.all_organizations else "org/" + args.organization
    apply = args.confirm_revoke is not None
    if apply and args.confirm_revoke != expected:
        parser.error("Revocation confirmation does not match the selected scope.")
    try:
        with SessionLocal() as db:
            organizations, sessions = recover(db, organization_id=args.organization, apply=apply)
    except (ValueError, SQLAlchemyError):
        raise SystemExit("Recovery failed. Check the database, organization and migrations.") from None
    if apply:
        print(f"Pending logins invalidated. Organizations affected = {organizations}. "
              f"Session records revoked = {sessions}.")
    else:
        print(f"Preview only. Organizations selected = {organizations}. Unrevoked session records = {sessions}. "
              "Applying also invalidates pending logins.")


if __name__ == "__main__":
    main()
