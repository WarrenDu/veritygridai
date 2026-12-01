import os
from hmac import compare_digest

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer


bearer = HTTPBearer(auto_error=False)


def require_demo_operator(organization_id: str, role: str, auth: HTTPAuthorizationCredentials | None) -> None:
    configured = os.environ.get(f"VERITYGRID_DEMO_{role}_TOKEN", "")
    if (organization_id != "demo-org" or len(configured) < 32 or auth is None
            or not compare_digest(configured.encode(), auth.credentials.encode())):
        raise HTTPException(401, "Operator authentication required", headers={"WWW-Authenticate": "Bearer"})
