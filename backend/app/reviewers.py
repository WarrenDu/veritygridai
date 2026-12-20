"""Trusted-host staging and internal session-authorized reviewer administration."""
import argparse
from getpass import GetPassWarning, getpass
import warnings
from os import getenv

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .audit import append_audit
from .db import SessionLocal, write_transaction
from .identities import validate_identity
from .models import OperatorSession, OrganizationMembership, PendingReviewer, UserIdentity, utcnow
from .sessions import MutationProof, authorized_session, invalidate_pending_logins


def _existing(db, issuer, subject):
    return db.scalar(select(UserIdentity.id).where(
        UserIdentity.issuer == issuer, UserIdentity.subject == subject,
    )) is not None


def stage(db: Session, *, organization_id: str, issuer: str, subject: str) -> str:
    """Trusted host only. Independently verify the provider subject before staging."""
    validate_identity(issuer, subject)
    with write_transaction(db):
        admin = db.scalar(select(OrganizationMembership.user_id).join(
            UserIdentity, UserIdentity.id == OrganizationMembership.user_id,
        ).where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.role == "ADMIN", OrganizationMembership.disabled_at.is_(None),
            UserIdentity.activated_at.is_not(None), UserIdentity.disabled_at.is_(None),
        ).limit(1))
        pending = db.scalar(select(PendingReviewer.id).where(
            PendingReviewer.issuer == issuer, PendingReviewer.subject == subject,
        ))
        if not admin or pending or _existing(db, issuer, subject):
            raise ValueError("Cannot stage this reviewer.")
        request = PendingReviewer(organization_id=organization_id, issuer=issuer, subject=subject)
        db.add(request)
        db.flush()
        append_audit(db, organization_id, {
            "event": "reviewer_staged", "request_id": request.id,
        }, operator_id="system:reviewer-staging")
        return request.id


def decide(db: Session, *, token: str, proof: MutationProof, organization_id: str,
           request_id: str, approve: bool) -> str | None:
    """Consume a staged request once. The caller cannot select a role or substitute a subject."""
    if type(approve) is not bool:
        raise ValueError("Expected an explicit decision.")
    with authorized_session(db, token=token, proof=proof, organization_id=organization_id,
                            role="ADMIN", method="POST") as actor:
        request = db.scalar(select(PendingReviewer).where(
            PendingReviewer.id == request_id, PendingReviewer.organization_id == organization_id,
        ).execution_options(populate_existing=True))
        if request is None:
            raise HTTPException(404, "Reviewer request unavailable")
        payload = {"event": "reviewer_rejected", "request_id": request.id}
        user_id = None
        if approve:
            validate_identity(request.issuer, request.subject)
            if _existing(db, request.issuer, request.subject):
                raise HTTPException(409, "Identity already enrolled")
            user = UserIdentity(issuer=request.issuer, subject=request.subject, activated_at=utcnow())
            db.add(user)
            db.flush()
            user_id = user.id
            db.add(OrganizationMembership(organization_id=organization_id, user_id=user_id, role="REVIEWER"))
            invalidate_pending_logins(db, organization_id)
            payload.update(event="reviewer_approved", user_id=user_id)
        db.delete(request)
        append_audit(db, organization_id, payload, operator_id=actor)
        return user_id


def disable(db: Session, *, token: str, proof: MutationProof, organization_id: str, user_id: str) -> None:
    """Disable only the selected organization membership, preserving unrelated access."""
    with authorized_session(db, token=token, proof=proof, organization_id=organization_id,
                            role="ADMIN", method="POST") as actor:
        member = db.get(OrganizationMembership, (organization_id, user_id), populate_existing=True)
        if member is None or member.role != "REVIEWER" or member.disabled_at is not None:
            raise HTTPException(404, "Reviewer unavailable")
        member.disabled_at = utcnow()
        revoked = db.execute(update(OperatorSession).where(
            OperatorSession.organization_id == organization_id, OperatorSession.user_id == user_id,
            OperatorSession.revoked_at.is_(None),
        ).values(revoked_at=member.disabled_at))
        append_audit(db, organization_id, {
            "event": "reviewer_disabled", "user_id": user_id, "revoked_count": revoked.rowcount,
        }, operator_id=actor)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--confirm-organization", required=True)
    parser.add_argument("--issuer", required=True)
    args = parser.parse_args(argv)
    if not getenv("VERITYGRID_DATABASE_URL") or not args.organization or args.organization != args.confirm_organization:
        parser.error("Set an explicit database URL and confirm the target organization.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            subject = getpass("Verified provider subject (hidden): ")
        with SessionLocal() as db:
            request_id = stage(db, organization_id=args.organization, issuer=args.issuer, subject=subject)
    except (EOFError, GetPassWarning, OSError, ValueError, SQLAlchemyError):
        raise SystemExit("Staging failed. Check the target, active admin, identity and migrations.") from None
    print(f"Reviewer request {request_id} staged. No access granted.")


if __name__ == "__main__":
    main()
