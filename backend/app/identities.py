"""Trusted offline identity administration. No HTTP handlers or login credentials."""

import argparse
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .audit import append_audit
from .db import SessionLocal, write_transaction
from .models import OperatorSession, Organization, OrganizationMembership, PendingReviewer, UserIdentity, utcnow
from .sessions import invalidate_pending_logins


def validate_issuer(issuer: str) -> None:
    parsed = urlsplit(issuer)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or "?" in issuer or "#" in issuer or len(issuer) > 512
            or any(c.isspace() for c in issuer) or not issuer.isprintable()):
        raise ValueError("Expected an HTTPS issuer.")


def validate_identity(issuer: str, subject: str) -> None:
    validate_issuer(issuer)
    if not 1 <= len(subject) <= 255 or subject != subject.strip() or not subject.isprintable():
        raise ValueError("Expected an HTTPS issuer and a nonblank subject.")


def bootstrap_admin(db: Session, *, organization_id: str, issuer: str, subject: str) -> str:
    """Create the first human administrator only. Caller controls the database host."""
    validate_identity(issuer, subject)
    with write_transaction(db):
        if db.scalar(select(PendingReviewer.id).where(
            PendingReviewer.issuer == issuer, PendingReviewer.subject == subject,
        )) is not None:
            raise ValueError("Pending reviewer cannot be bootstrapped as administrator.")
        if db.get(Organization, organization_id) is None:
            raise ValueError("Unknown organization.")
        existing = db.scalar(select(OrganizationMembership.user_id).where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.role == "ADMIN",
        ).limit(1))
        if existing is not None:
            raise ValueError("An administrator membership already exists, including disabled memberships.")
        if db.scalar(select(UserIdentity.id).where(
            UserIdentity.issuer == issuer, UserIdentity.subject == subject,
        )) is not None:
            raise ValueError("Identity already exists. Bootstrap cannot grant additional access.")
        user = UserIdentity(issuer=issuer, subject=subject, activated_at=utcnow())
        db.add(user)
        db.flush()
        db.add(OrganizationMembership(organization_id=organization_id, user_id=user.id, role="ADMIN"))
        invalidate_pending_logins(db, organization_id)
        append_audit(db, organization_id, {"event": "initial_admin_provisioned", "user_id": user.id},
                     operator_id="system:identity-bootstrap")
        return user.id


def set_account_active(db: Session, *, user_id: str, active: bool) -> None:
    """Trusted host only. A disabled account cannot be silently reactivated."""
    if type(active) is not bool:
        raise ValueError("Expected a boolean activation state.")
    with write_transaction(db):
        user = db.get(UserIdentity, user_id, populate_existing=True)
        if user is None or user.disabled_at is not None:
            raise ValueError("Unknown or disabled account.")
        if active:
            if user.activated_at is not None:
                return
            user.activated_at = utcnow()
        else:
            user.disabled_at = utcnow()
            db.execute(update(OperatorSession).where(
                OperatorSession.user_id == user_id, OperatorSession.revoked_at.is_(None),
            ).values(revoked_at=user.disabled_at))
        organizations = db.scalars(select(OrganizationMembership.organization_id).where(
            OrganizationMembership.user_id == user_id,
        )).all()
        for organization_id in organizations:
            if active:
                invalidate_pending_logins(db, organization_id)
            append_audit(db, organization_id, {
                "event": "user_activated" if active else "user_disabled", "user_id": user_id,
            }, operator_id="system:identity-maintenance")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--confirm-organization", required=True, help="Repeat the target organization ID")
    parser.add_argument("--issuer", required=True)
    parser.add_argument("--subject", required=True, help="Independently verified provider subject")
    args = parser.parse_args(argv)
    if not args.organization or args.organization != args.confirm_organization:
        parser.error("Organization confirmation must match.")
    try:
        with SessionLocal() as db:
            bootstrap_admin(db, organization_id=args.organization, issuer=args.issuer, subject=args.subject)
    except (ValueError, SQLAlchemyError):
        raise SystemExit("Provisioning failed. Check the target, identity, existing grants and migrations.") from None
    print("Initial administrator provisioned. Browser login remains disabled.")


if __name__ == "__main__":
    main()
