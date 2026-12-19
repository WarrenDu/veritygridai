"""Generate a disposable Keycloak realm inside a private, temporary directory."""
import json
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

subject = str(uuid4())
password = token_urlsafe(32)
secret = token_urlsafe(32)
realm = {
    "realm": "rehearsal", "enabled": True, "registrationAllowed": False,
    "users": [{
        "id": subject, "username": "operator", "enabled": True,
        "firstName": "Demo", "lastName": "Operator", "email": "operator@example.invalid",
        "emailVerified": True,
        "credentials": [{"type": "password", "value": password, "temporary": False}],
    }],
    "clients": [{
        "clientId": "dashboard", "protocol": "openid-connect", "secret": secret,
        "publicClient": False, "standardFlowEnabled": True, "directAccessGrantsEnabled": False,
        "redirectUris": ["https://127.0.0.1:18444/auth/callback"],
        "attributes": {"pkce.code.challenge.method": "S256"},
    }],
}
Path("rehearsal-realm.json").write_text(json.dumps(realm))
Path("client.json").write_text(json.dumps({"subject": subject, "secret": secret}))
Path("password").write_text(password + "\n")
