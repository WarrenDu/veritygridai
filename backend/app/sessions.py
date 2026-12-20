"""Internal session lifecycle. No HTTP adapter or identity-provider trust is installed here."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
from math import ceil
from secrets import token_urlsafe
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .audit import append_audit
from .db import write_transaction
from .models import OperatorSession, SessionGeneration, UserIdentity, utcnow
from .operators import OperatorRole, require_membership

IDLE = timedelta(minutes=30)
ABSOLUTE = timedelta(hours=8)


@dataclass(frozen=True, repr=False)
class SessionSecrets:
    token: str
    csrf: str


@dataclass(frozen=True, repr=False)
class MutationProof:
    csrf: str
    origin: str
    trusted_origin: str  # Must be deployment configuration, never derived from request headers.


def _digest(value: str) -> str:
    if not isinstance(value, str) or len(value) != 43 or not value.isascii():
        raise HTTPException(401, "Invalid session credential")
    return sha256(value.encode("ascii")).hexdigest()


def _check_mutation(row: OperatorSession, proof: MutationProof) -> None:
    trusted = urlsplit(proof.trusted_origin)
    if (trusted.scheme != "https" or not trusted.hostname or trusted.username is not None
            or proof.trusted_origin != "https://" + trusted.netloc or proof.origin != proof.trusted_origin
            or not compare_digest(_digest(proof.csrf), row.csrf_digest)):
        raise HTTPException(403, "Invalid session mutation")


def _issue(db, user_id, organization_id, role, now, expires_at):
    actor = require_membership(db, user_id=user_id, organization_id=organization_id, role=role)
    secrets = SessionSecrets(token_urlsafe(32), token_urlsafe(32))
    db.add(OperatorSession(
        token_digest=_digest(secrets.token), csrf_digest=_digest(secrets.csrf),
        user_id=user_id, organization_id=organization_id, role=role, issued_at=now,
        idle_until=min(now + IDLE, expires_at), expires_at=expires_at,
    ))
    append_audit(db, organization_id, {"event": "session_issued", "role": role}, operator_id=actor)
    return secrets


def login_generation(db: Session, organization_id: str) -> int:
    return db.scalar(select(SessionGeneration.generation).where(
        SessionGeneration.organization_id == organization_id,
    )) or 0


def invalidate_pending_logins(db: Session, organization_id: str) -> None:
    """Called only inside the serialized grant or recovery transaction."""
    row = db.get(SessionGeneration, organization_id, populate_existing=True)
    if row is None:
        db.add(SessionGeneration(organization_id=organization_id, generation=1))
    else:
        row.generation += 1


def issue_after_verification(db: Session, *, issuer: str, subject: str, generation: int,
                             organization_id: str, role: OperatorRole) -> SessionSecrets:
    """Only call after independent OIDC validation. Never bind this directly to request data."""
    with write_transaction(db):
        if type(generation) is not int or generation != login_generation(db, organization_id):
            raise HTTPException(401, "Login expired")
        user_id = db.scalar(select(UserIdentity.id).where(
            UserIdentity.issuer == issuer, UserIdentity.subject == subject,
        ))
        if user_id is None:
            raise HTTPException(403, "Organization access denied")
        now = utcnow()
        return _issue(db, user_id, organization_id, role, now, now + ABSOLUTE)


def _resolve(db, token, now):
    row = db.scalar(select(OperatorSession).where(
        OperatorSession.token_digest == _digest(token),
        OperatorSession.revoked_at.is_(None),
        OperatorSession.issued_at <= now,
        OperatorSession.idle_until > now,
        OperatorSession.expires_at > now,
    ).execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(401, "Inactive session")
    return row


def _expiry(row):
    # SQLite returns naive UTC datetimes.
    return row.expires_at.replace(tzinfo=timezone.utc) if row.expires_at.tzinfo is None else row.expires_at


@contextmanager
def session_scope(db: Session, token: str):
    """Resolve read-only dashboard scope from the cookie without extending idle time."""
    with write_transaction(db):
        row = _resolve(db, token, utcnow())
        require_membership(db, user_id=row.user_id, organization_id=row.organization_id, role=row.role)
        idle = row.idle_until
        if idle.tzinfo is None:
            idle = idle.replace(tzinfo=timezone.utc)
        remaining = ceil((min(idle, _expiry(row)) - utcnow()).total_seconds() * 1000)
        if remaining <= 0:
            raise HTTPException(401, "Inactive session")
        yield row.organization_id, row.role, remaining


@contextmanager
def authorized_session(db: Session, *, token: str, organization_id: str, role: OperatorRole,
                       method: str, proof: MutationProof | None = None):
    """Authorize and execute in the same serialized transaction. Pass the actual HTTP method."""
    with write_transaction(db):
        now = utcnow()
        row = _resolve(db, token, now)
        if row.organization_id != organization_id or row.role != role:
            raise HTTPException(403, "Organization access denied")
        if method not in ("GET", "HEAD"):
            if proof is None:
                raise HTTPException(403, "Missing session mutation proof")
            _check_mutation(row, proof)
        actor = require_membership(db, user_id=row.user_id, organization_id=organization_id, role=role)
        row.idle_until = min(now + IDLE, _expiry(row))
        yield actor


def revoke_or_switch(db: Session, *, token: str, proof: MutationProof,
                     target: tuple[str, OperatorRole] | None = None) -> SessionSecrets | None:
    """Logout by default. Switching rotates both secrets without extending absolute lifetime."""
    with write_transaction(db):
        now = utcnow()
        row = _resolve(db, token, now)
        _check_mutation(row, proof)
        if target is not None:
            require_membership(db, user_id=row.user_id, organization_id=row.organization_id, role=row.role)
        row.revoked_at = now
        append_audit(db, row.organization_id, {"event": "session_revoked"}, operator_id="user:" + row.user_id)
        if target is not None:
            return _issue(db, row.user_id, *target, now, _expiry(row))
        return None
