from datetime import datetime, timezone

from app.credentials import CredentialOptions, grant_allows
from app.models import CredentialGrant


def test_grant_enforces_scope_and_expires_at_exact_boundary():
    expiration = datetime(2026, 12, 2, 12)
    grant = CredentialGrant(scopes=["verify"], expires_at=expiration)
    before = datetime(2026, 12, 2, 11, 59, tzinfo=timezone.utc)

    assert grant_allows(grant, "verify", before)
    assert grant_allows(grant, "simulate", before)
    assert not grant_allows(grant, "execute", before)
    assert not grant_allows(grant, "verify", expiration.replace(tzinfo=timezone.utc))
    assert not grant_allows(grant, "simulate", expiration.replace(tzinfo=timezone.utc))


def test_simulation_scope_is_additive_without_granting_verification():
    assert CredentialOptions().scopes == {"verify", "execute"}
    expiration = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    grant = CredentialGrant(scopes=["simulate", "execute"], expires_at=expiration)
    before = datetime(2026, 12, 2, 11, 59, tzinfo=timezone.utc)
    assert grant_allows(grant, "simulate", before)
    assert grant_allows(grant, "execute", before)
    assert not grant_allows(grant, "verify", before)
    assert not grant_allows(grant, "simulate", expiration)
