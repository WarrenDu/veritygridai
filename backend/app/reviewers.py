"""Trusted-host staging and internal session-authorized reviewer administration."""
import argparse
from datetime import timedelta, timezone
import json
import os
from getpass import GetPassWarning, getpass
from pathlib import Path
from uuid import UUID
import warnings

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .audit import append_audit, verified_audit_head
from .audit_checkpoints import configured_checkpoint
from .db import SessionLocal, write_transaction
from .identities import validate_identity, validate_issuer
from .models import OperatorSession, Organization, OrganizationMembership, PendingReviewer, UserIdentity, utcnow
from .sessions import MutationProof, authorized_session, invalidate_pending_logins
from .textfile_metrics import publish_gauges


REVIEW_WINDOW = timedelta(hours=24)
QUEUE_LIMIT = 5
CLEANUP_LIMIT = 100


def _host_actor():
    # Use the effective OS identity, never a caller-controlled login environment variable.
    if os.name == "nt":
        name = os.getlogin()
        if not name.strip() or not name.isprintable():
            raise ValueError("Unable to identify host operator")
        return "host:windows:" + name
    return f"host:uid:{os.geteuid()}"


def _eligible(now):
    return (PendingReviewer.created_at > now - REVIEW_WINDOW, PendingReviewer.created_at <= now)


def pending_summary(db: Session, organization_id: str) -> dict:
    """Projection for an already authorized admin in the current session transaction."""
    rows = db.execute(select(PendingReviewer.id, PendingReviewer.created_at).where(
        PendingReviewer.organization_id == organization_id, *_eligible(utcnow()),
    ).order_by(PendingReviewer.created_at, PendingReviewer.id).limit(QUEUE_LIMIT + 1)).all()
    items = []
    for request_id, created in rows[:QUEUE_LIMIT]:
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        items.append({"request_id": request_id, "expires_at": (created + REVIEW_WINDOW).isoformat()})
    return {"items": items, "has_more": len(rows) > QUEUE_LIMIT}


def request_outcome(db: Session, *, organization_id: str, request_id: str, require_checkpoint: bool = False,
                    include_actors: bool = False) -> dict:
    """Report recorded events only. A historical grant does not establish current access."""
    if str(UUID(request_id)) != request_id:
        raise ValueError("Invalid request ID")
    result = {}
    actors = []

    def record_actor(sequence, payload):
        if include_actors:
            actor = payload.get("operator_id")
            if actor is not None and (not isinstance(actor, str) or not actor.strip() or not actor.isprintable()):
                raise ValueError("Invalid reviewer audit actor")
            actors.append({"sequence": sequence, "event": payload["event"], "operator_id": actor})

    def collect(sequence, payload):
        if not isinstance(payload, dict):
            raise ValueError("Invalid audit payload")
        event = payload.get("event")
        if event == "reviewer_disabled" and "user_id" in result and payload.get("user_id") == result["user_id"]:
            result["disabled_sequence"] = sequence
            record_actor(sequence, payload)
            return
        if payload.get("request_id") != request_id or event not in (
            "reviewer_staged", "reviewer_approved", "reviewer_rejected", "reviewer_expired",
        ):
            return
        if event == "reviewer_staged":
            if result:
                raise ValueError("Duplicate staging event")
        elif result.get("outcome") != "staged":
            raise ValueError("Inconsistent reviewer history")
        if event == "reviewer_approved":
            user_id = payload.get("user_id")
            if not isinstance(user_id, str) or str(UUID(user_id)) != user_id:
                raise ValueError("Invalid grant ID")
            result["user_id"] = user_id
        result.update(outcome=event.removeprefix("reviewer_"), event_sequence=sequence)
        record_actor(sequence, payload)

    head = verified_audit_head(db, organization_id, visit=collect)
    if head is None or not result:
        raise ValueError("Reviewer history unavailable")
    if require_checkpoint:
        body = configured_checkpoint(organization_id)
        if body is None or head != (body.sequence, body.record_hash):
            raise ValueError("Checkpoint does not cover the verified history")
        result["checkpoint_sequence"] = body.sequence
    if include_actors:
        result["actors"] = actors
    return {"verified_through": head[0], **result}


def cleanup_status(db: Session, *, organization_id: str) -> dict:
    """Read the entire expired backlog without loading candidate identities."""
    if db.get(Organization, organization_id) is None:
        raise ValueError("Unknown organization")
    cutoff = utcnow() - REVIEW_WINDOW
    count, oldest = db.execute(select(func.count(), func.min(PendingReviewer.created_at)).where(
        PendingReviewer.organization_id == organization_id,
        PendingReviewer.created_at <= cutoff,
    )).one()
    if oldest is not None and oldest.tzinfo is None:
        oldest = oldest.replace(tzinfo=timezone.utc)
    return {
        "expired_count": count,
        "oldest_overdue_seconds": int((cutoff - oldest).total_seconds()) if oldest is not None else None,
        "batch_limit": CLEANUP_LIMIT,
    }


def expire(db: Session, *, organization_id: str, apply: bool) -> int:
    """Trusted host only. Remove at most one tenant's batch with atomic audit writes."""
    if type(apply) is not bool:
        raise ValueError("Explicit cleanup mode required")
    with write_transaction(db):
        if db.get(Organization, organization_id) is None:
            raise ValueError("Unknown organization")
        rows = db.scalars(select(PendingReviewer).where(
            PendingReviewer.organization_id == organization_id,
            PendingReviewer.created_at <= utcnow() - REVIEW_WINDOW,
        ).order_by(PendingReviewer.created_at, PendingReviewer.id).limit(CLEANUP_LIMIT)).all()
        if apply:
            actor = _host_actor()
            for row in rows:
                db.delete(row)
                append_audit(db, organization_id, {
                    "event": "reviewer_expired", "request_id": row.id,
                }, operator_id=actor)
        return len(rows)


def _existing(db, issuer, subject):
    return db.scalar(select(UserIdentity.id).where(
        UserIdentity.issuer == issuer, UserIdentity.subject == subject,
    )) is not None


def _has_active_admin(db: Session, organization_id: str, issuer: str) -> bool:
    return db.scalar(select(OrganizationMembership.user_id).join(
        UserIdentity, UserIdentity.id == OrganizationMembership.user_id,
    ).where(
        OrganizationMembership.organization_id == organization_id,
        OrganizationMembership.role == "ADMIN", OrganizationMembership.disabled_at.is_(None),
        UserIdentity.issuer == issuer, UserIdentity.activated_at.is_not(None), UserIdentity.disabled_at.is_(None),
    ).limit(1)) is not None


def onboarding_preflight(db: Session, *, organization_id: str, issuer: str) -> dict:
    """Check the local prerequisites for the single-provider reviewer preview."""
    validate_issuer(issuer)
    if db.get(Organization, organization_id) is None:
        raise ValueError("Unknown organization")
    actor = _host_actor()
    has_admin = _has_active_admin(db, organization_id, issuer)
    now = utcnow()
    expired, future, mismatched = db.execute(select(
        func.count().filter(PendingReviewer.created_at <= now - REVIEW_WINDOW),
        func.count().filter(PendingReviewer.created_at > now),
        func.count().filter(*_eligible(now), PendingReviewer.issuer != issuer),
    ).where(PendingReviewer.organization_id == organization_id)).one()
    return {
        "host_actor": actor,
        "review_window_seconds": int(REVIEW_WINDOW.total_seconds()),
        "active_admin_for_issuer": has_admin,
        "expired_count": expired,
        "future_count": future,
        "eligible_other_issuer_count": mismatched,
    }


def stage(db: Session, *, organization_id: str, issuer: str, subject: str) -> str:
    """Trusted host only. Independently verify the provider subject before staging."""
    validate_identity(issuer, subject)
    with write_transaction(db):
        has_admin = _has_active_admin(db, organization_id, issuer)
        pending = db.scalar(select(PendingReviewer.id).where(
            PendingReviewer.issuer == issuer, PendingReviewer.subject == subject,
        ))
        if not has_admin or pending or _existing(db, issuer, subject):
            raise ValueError("Cannot stage this reviewer.")
        request = PendingReviewer(organization_id=organization_id, issuer=issuer, subject=subject, created_at=utcnow())
        db.add(request)
        db.flush()
        append_audit(db, organization_id, {
            "event": "reviewer_staged", "request_id": request.id,
        }, operator_id=_host_actor())
        return request.id


def decide(db: Session, *, token: str, proof: MutationProof, organization_id: str,
           request_id: str, approve: bool, verified_identity: tuple[str, str] | None = None) -> str | None:
    """Consume a staged request once. The caller cannot select a role or substitute a subject."""
    if type(approve) is not bool:
        raise ValueError("Expected an explicit decision.")
    with authorized_session(db, token=token, proof=proof, organization_id=organization_id,
                            role="ADMIN", method="POST") as actor:
        request = db.scalar(select(PendingReviewer).where(
            PendingReviewer.id == request_id, PendingReviewer.organization_id == organization_id, *_eligible(utcnow()),
        ).execution_options(populate_existing=True))
        if request is None or (approve and verified_identity != (request.issuer, request.subject)):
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
    parser.add_argument("--metrics-dir", type=Path, help="Publish cleanup status for a dedicated node exporter target")
    parser.add_argument("--require-checkpoint", action="store_true", help="Require a signed checkpoint at the audit head")
    parser.add_argument("--include-actors", action="store_true", help="Include recorded operator IDs in a request outcome")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--issuer", help="Stage a new reviewer for this issuer")
    modes.add_argument("--preflight-issuer", metavar="ISSUER", help="Check local onboarding prerequisites without changes")
    modes.add_argument("--request-outcome", metavar="REQUEST_ID", help="Check recorded reviewer events without changes")
    modes.add_argument("--cleanup-status", action="store_true", help="Report expired backlog as JSON, exit 3 if nonempty")
    modes.add_argument("--preview-expired", action="store_true", help="Count one batch without deleting")
    modes.add_argument("--expire", action="store_true", help="Delete one batch of expired requests")
    args = parser.parse_args(argv)
    if args.metrics_dir and not args.cleanup_status:
        parser.error("--metrics-dir requires --cleanup-status")
    if args.require_checkpoint and args.request_outcome is None:
        parser.error("--require-checkpoint requires --request-outcome")
    if args.include_actors and args.request_outcome is None:
        parser.error("--include-actors requires --request-outcome")
    if not os.getenv("VERITYGRID_DATABASE_URL") or not args.organization or args.organization != args.confirm_organization:
        parser.error("Set an explicit database URL and confirm the target organization.")
    try:
        if args.preflight_issuer is not None:
            with SessionLocal() as db:
                report = onboarding_preflight(db, organization_id=args.organization, issuer=args.preflight_issuer)
            print(json.dumps(report))
            if (not report["active_admin_for_issuer"] or report["expired_count"] or report["future_count"]
                    or report["eligible_other_issuer_count"]):
                raise SystemExit(3)
            return
        if args.request_outcome is not None:
            with SessionLocal() as db:
                outcome = request_outcome(db, organization_id=args.organization, request_id=args.request_outcome,
                                          require_checkpoint=args.require_checkpoint, include_actors=args.include_actors)
            print(json.dumps(outcome))
            return
        if args.cleanup_status:
            with SessionLocal() as db:
                status = cleanup_status(db, organization_id=args.organization)
            if args.metrics_dir:
                try:
                    publish_gauges(args.metrics_dir, "veritygrid_reviewer_cleanup", {
                        "last_check_timestamp_seconds": int(utcnow().timestamp()),
                        "expired_count": status["expired_count"],
                        "oldest_overdue_seconds": status["oldest_overdue_seconds"] or 0,
                        "batch_limit": status["batch_limit"],
                    })
                except OSError:
                    raise SystemExit("Cannot publish reviewer cleanup metrics.") from None
            print(json.dumps(status))
            if status["expired_count"]:
                raise SystemExit(3)
            return
        if args.preview_expired or args.expire:
            with SessionLocal() as db:
                count = expire(db, organization_id=args.organization, apply=args.expire)
            action = "Removed" if args.expire else "Preview only. Eligible"
            print(f"{action} = {count}. Batch limit = {CLEANUP_LIMIT}.")
            return
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            subject = getpass("Verified provider subject (hidden): ")
        with SessionLocal() as db:
            request_id = stage(db, organization_id=args.organization, issuer=args.issuer, subject=subject)
    except (EOFError, GetPassWarning, OSError, ValueError, SQLAlchemyError):
        if args.request_outcome is not None:
            if args.require_checkpoint:
                raise SystemExit("Outcome unavailable. Check the request, audit history and signed checkpoint.") from None
            raise SystemExit("Outcome unavailable. Check the organization, request ID and audit history.") from None
        raise SystemExit("Reviewer operation failed. Check the target, administrator, host account and migrations.") from None
    print(f"Reviewer request {request_id} staged. No access granted.")


if __name__ == "__main__":
    main()
