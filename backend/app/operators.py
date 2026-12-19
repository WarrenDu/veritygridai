import os
from functools import lru_cache
from hashlib import sha256
from hmac import compare_digest
from typing import Literal

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import OrganizationMembership, UserIdentity, utcnow


bearer = HTTPBearer(auto_error=False)
OperatorRole = Literal["ADMIN", "REVIEWER"]


def _permits(granted_org: str, granted_role: str, organization_id: str, role: OperatorRole) -> bool:
    return role in ("ADMIN", "REVIEWER") and granted_org == organization_id and granted_role == role


def require_membership(db: Session, *, user_id: str, organization_id: str, role: OperatorRole) -> str:
    """Internal only. user_id must come from a verified session, never from a request field."""
    membership = db.execute(
        select(OrganizationMembership.organization_id, OrganizationMembership.role)
        .join(UserIdentity, UserIdentity.id == OrganizationMembership.user_id)
        .where(
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.disabled_at.is_(None),
            UserIdentity.activated_at.is_not(None),
            UserIdentity.disabled_at.is_(None),
        )
    ).one_or_none()
    if membership is None or not _permits(membership.organization_id, membership.role, organization_id, role):
        raise HTTPException(403, "Organization access denied")
    return f"user:{user_id}"


class OperatorIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    organization_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,35}$")
    role: OperatorRole
    token_sha256: str = Field(pattern=r"^[a-f0-9]{64}$", repr=False)
    expires_at: AwareDatetime


_identities = TypeAdapter(list[OperatorIdentity])


@lru_cache(maxsize=1)
def parse_operator_identities(raw: str) -> tuple[OperatorIdentity, ...]:
    try:
        identities = _identities.validate_json(raw)
    except ValidationError:
        raise ValueError("VERITYGRID_OPERATOR_IDENTITIES must be a valid operator identity JSON array") from None
    if len({identity.id for identity in identities}) != len(identities):
        raise ValueError("Deployment operator IDs must be unique")
    if len({identity.token_sha256 for identity in identities}) != len(identities):
        raise ValueError("Deployment operator token hashes must be unique")
    return tuple(identities)


def deployment_operators() -> tuple[OperatorIdentity, ...] | None:
    raw = os.environ.get("VERITYGRID_OPERATOR_IDENTITIES")
    identities = parse_operator_identities(raw) if raw else None
    if os.getenv("VERITYGRID_MODE") == "production" and not identities:
        raise ValueError("Production requires operator identities")
    return identities


def require_operator(
    organization_id: str, role: OperatorRole, auth: HTTPAuthorizationCredentials | None,
) -> str | None:
    identities = deployment_operators()
    if auth is not None:
        if identities is None:
            configured = os.environ.get(f"VERITYGRID_DEMO_{role}_TOKEN", "")
            if (_permits("demo-org", role, organization_id, role) and len(configured) >= 32
                    and compare_digest(configured.encode(), auth.credentials.encode())):
                return None
        elif len(auth.credentials) >= 32:
            digest = sha256(auth.credentials.encode()).hexdigest()
            now = utcnow()
            for identity in identities:
                if (_permits(identity.organization_id, identity.role, organization_id, role)
                        and now < identity.expires_at and compare_digest(identity.token_sha256, digest)):
                    return identity.id
    raise HTTPException(401, "Operator authentication required", headers={"WWW-Authenticate": "Bearer"})
