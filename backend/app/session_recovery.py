"""Trusted-host emergency revocation of human browser sessions. Preview by default."""
import argparse
from os import getenv
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError

from .audit import append_audit, verified_audit_head
from .db import SessionLocal, write_transaction
from .models import OperatorSession, Organization, utcnow
from .sessions import invalidate_pending_logins, login_generation


def _targets(db, organization_id):
    query = select(Organization.id).order_by(Organization.id)
    if organization_id is not None:
        query = query.where(Organization.id == organization_id)
    targets = db.scalars(query).all()
    if not targets:
        raise ValueError("No matching organization")
    return targets


def recover(db, *, organization_id: str | None, apply: bool) -> tuple[int, int, str | None]:
    """None explicitly selects every organization, including those with pending logins only."""
    with write_transaction(db):
        targets = _targets(db, organization_id)
        recovery_id = str(uuid4()) if apply else None
        now = utcnow()
        total = 0
        for org in targets:
            criteria = (OperatorSession.organization_id == org, OperatorSession.revoked_at.is_(None))
            count = db.scalar(select(func.count()).select_from(OperatorSession).where(*criteria))
            total += count
            if not apply:
                continue
            invalidate_pending_logins(db, org)
            db.execute(update(OperatorSession).where(*criteria).values(revoked_at=now))
            append_audit(db, org, {
                "event": "emergency_session_revocation",
                "recovery_id": recovery_id,
                "organization_count": len(targets),
                "login_generation": login_generation(db, org),
                "scope": "deployment" if organization_id is None else "organization",
                "revoked_count": count,
            }, operator_id="system:session-recovery")
        return len(targets), total, recovery_id


def verify_recovery(db, *, organization_id: str | None, recovery_id: str) -> int:
    """Check one committed run under the same serialization lock, without changing records."""
    if str(UUID(recovery_id)) != recovery_id:
        raise ValueError("Invalid recovery ID")
    scope = "deployment" if organization_id is None else "organization"
    with write_transaction(db):
        targets = _targets(db, organization_id)
        for org in targets:
            matches = []

            def collect(sequence, payload):
                if not isinstance(payload, dict):
                    raise ValueError("Invalid audit payload")
                if payload.get("event") == "emergency_session_revocation" and payload.get("recovery_id") == recovery_id:
                    matches.append(payload)

            head = verified_audit_head(db, org, visit=collect)
            if head is None or len(matches) != 1:
                raise ValueError("Recovery history unavailable")
            event = matches[0]
            generation = login_generation(db, org)
            if (event.get("scope") != scope or event.get("organization_count") != len(targets)
                    or generation <= 0 or event.get("login_generation") != generation):
                raise ValueError("Recovery state changed")
            remaining = db.scalar(select(OperatorSession.organization_id).where(
                OperatorSession.organization_id == org, OperatorSession.revoked_at.is_(None),
            ).limit(1))
            if remaining is not None:
                raise ValueError("Unrevoked sessions remain")
        return len(targets)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--organization")
    scope.add_argument("--all-organizations", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--confirm-revoke", help="Repeat org/<ID> or enter all-organizations to apply")
    mode.add_argument("--verify-recovery", metavar="ID", help="Check a completed recovery without revoking sessions")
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
            if args.verify_recovery is not None:
                count = verify_recovery(db, organization_id=args.organization, recovery_id=args.verify_recovery)
                print(f"Recovery verified. Organizations checked = {count}. Unrevoked session records = 0.")
                return
            organizations, sessions, recovery_id = recover(db, organization_id=args.organization, apply=apply)
    except (ValueError, SQLAlchemyError):
        if args.verify_recovery is not None:
            raise SystemExit("Recovery verification failed. Check the ID, scope, audit history and session state.") from None
        raise SystemExit("Recovery failed. Check the database, organization and migrations.") from None
    if apply:
        print(f"Pending logins invalidated. Organizations affected = {organizations}. "
              f"Session records revoked = {sessions}. Recovery ID = {recovery_id}")
    else:
        print(f"Preview only. Organizations selected = {organizations}. Unrevoked session records = {sessions}. "
              "Applying also invalidates pending logins.")


if __name__ == "__main__":
    main()
