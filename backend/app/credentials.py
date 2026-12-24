from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from .models import CredentialGrant, utcnow


Scope = Literal["simulate", "verify", "execute"]


class CredentialOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scopes: set[Scope] = Field(default_factory=lambda: {"verify", "execute"}, min_length=1)
    expires_in_hours: int = Field(default=24, ge=1, le=720, strict=True)


def grant_allows(grant: CredentialGrant, scope: Scope, now: datetime) -> bool:
    expires_at = grant.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    # Existing verification grants include dry runs. The reverse would permit writes.
    allowed = scope in grant.scopes or (scope == "simulate" and "verify" in grant.scopes)
    return now < expires_at and allowed


def grant_snapshot(grant: CredentialGrant) -> dict:
    """Copy only the grant metadata before a rotation replaces it in the session."""
    expiry = grant.expires_at
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    return {"scopes": sorted(grant.scopes), "expires_at": expiry.astimezone(timezone.utc).isoformat()}


def issue_grant(db: Session, agent_id: str, options: CredentialOptions) -> CredentialGrant:
    grant = CredentialGrant(
        agent_id=agent_id,
        scopes=sorted(options.scopes),
        expires_at=utcnow() + timedelta(hours=options.expires_in_hours),
    )
    return db.merge(grant)
