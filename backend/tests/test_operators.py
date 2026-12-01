import json
from datetime import datetime, timezone
from hashlib import sha256

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from app import operators


TOKEN = "unit-test-operator-token-1234567890"


def identity():
    return {
        "id": "unit-admin",
        "organization_id": "unit-org",
        "role": "ADMIN",
        "token_sha256": sha256(TOKEN.encode()).hexdigest(),
        "expires_at": "2030-01-01T00:00:00Z",
    }


@pytest.mark.parametrize("entries", [
    lambda entry: [entry, {**entry, "id": "second-admin"}],
    lambda entry: [entry, {**entry, "token_sha256": "0" * 64}],
    lambda entry: [{**entry, "expires_at": "2030-01-01T00:00:00"}],
    lambda entry: [{**entry, "token_sha256": "plaintext-token"}],
    lambda entry: [{**entry, "role": "OWNER"}],
])
def test_deployment_identity_config_rejects_invalid_entries(entries):
    with pytest.raises(ValueError):
        operators.parse_operator_identities(json.dumps(entries(identity())))


def test_operator_is_denied_at_exact_expiration(monkeypatch):
    monkeypatch.setenv("VERITYGRID_OPERATOR_IDENTITIES", json.dumps([identity()]))
    auth = HTTPAuthorizationCredentials(scheme="Bearer", credentials=TOKEN)
    monkeypatch.setattr(operators, "utcnow", lambda: datetime(2029, 12, 31, 23, 59, 59, tzinfo=timezone.utc))
    assert operators.require_operator("unit-org", "ADMIN", auth) == "unit-admin"

    monkeypatch.setattr(operators, "utcnow", lambda: datetime(2030, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(HTTPException) as error:
        operators.require_operator("unit-org", "ADMIN", auth)
    assert error.value.status_code == 401
