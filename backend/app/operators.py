import os
from functools import lru_cache
from hashlib import sha256
from hmac import compare_digest
from typing import Literal

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from .models import utcnow


bearer = HTTPBearer(auto_error=False)
OperatorRole = Literal["ADMIN", "REVIEWER"]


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
            if (organization_id == "demo-org" and len(configured) >= 32
                    and compare_digest(configured.encode(), auth.credentials.encode())):
                return None
        elif len(auth.credentials) >= 32:
            digest = sha256(auth.credentials.encode()).hexdigest()
            now = utcnow()
            for identity in identities:
                if (identity.organization_id == organization_id and identity.role == role
                        and now < identity.expires_at and compare_digest(identity.token_sha256, digest)):
                    return identity.id
    raise HTTPException(401, "Operator authentication required", headers={"WWW-Authenticate": "Bearer"})
