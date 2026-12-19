"""Single-provider OIDC integration for review. No routes installed on the gateway."""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from secrets import token_urlsafe
from urllib.parse import urlsplit

from authlib.integrations.httpx_client import OAuth2Client
from authlib.oidc.core import CodeIDToken
from fastapi import HTTPException
from joserfc import jwt
from joserfc.jwk import KeySet
from sqlalchemy.orm import Session

from .sessions import SessionSecrets, issue_after_verification

LOGIN_TTL = 300


@dataclass(frozen=True, repr=False)
class Provider:
    issuer: str
    client_id: str
    client_secret: str
    authorization_endpoint: str
    token_endpoint: str
    origin: str
    public_keys: KeySet

    def __post_init__(self):
        for value in (self.issuer, self.authorization_endpoint, self.token_endpoint, self.origin):
            url = urlsplit(value)
            if (url.scheme != "https" or not url.hostname or url.username is not None
                    or "#" in value or "?" in value or chr(92) in value or not value.isprintable()
                    or any(c.isspace() for c in value)):
                raise ValueError("Expected a fixed HTTPS provider URL")
        if self.origin != "https://" + urlsplit(self.origin).netloc or not self.client_id or not self.client_secret:
            raise ValueError("Invalid client configuration")

    @property
    def callback(self):
        return self.origin + "/auth/callback"


def _transaction_key(state: str, browser: str) -> str:
    if not all(isinstance(v, str) and re.fullmatch("[A-Za-z0-9_-]{43}", v) for v in (state, browser)):
        raise HTTPException(400, "Invalid login transaction")
    return "veritygrid:oidc:" + sha256((state + "." + browser).encode()).hexdigest()


class LoginFlow:
    """Use a trusted Redis connection with SET NX EX and atomic GETDEL across replicas."""

    def __init__(self, provider: Provider, store, *, transport=None):
        self.provider = provider
        self.store = store
        self.transport = transport

    def _client(self):
        p = self.provider
        return OAuth2Client(p.client_id, p.client_secret, scope="openid", redirect_uri=p.callback,
                            code_challenge_method="S256", token_endpoint_auth_method="client_secret_basic",
                            follow_redirects=False, trust_env=False, timeout=10, transport=self.transport)

    def start(self, organization: str, role: str) -> tuple[str, str]:
        if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,35}", organization) or role not in ("ADMIN", "REVIEWER"):
            raise HTTPException(400, "Invalid organization or role")
        browser, state, nonce, verifier = (token_urlsafe(32) for _ in range(4))
        p = self.provider
        with self._client() as client:
            url, _ = client.create_authorization_url(p.authorization_endpoint, state=state,
                                                     nonce=nonce, code_verifier=verifier)
        data = dict(issuer=p.issuer, client=p.client_id, callback=p.callback, nonce=nonce,
                    verifier=verifier, organization=organization, role=role)
        if not self.store.set(_transaction_key(state, browser), json.dumps(data), nx=True, ex=LOGIN_TTL):
            raise HTTPException(503, "Login unavailable")
        return url, browser

    def finish(self, db: Session, *, browser: str, state: str, code: str) -> SessionSecrets:
        raw = self.store.getdel(_transaction_key(state, browser))
        if not raw or not code:
            raise HTTPException(400, "Invalid login transaction")
        p = self.provider
        data = json.loads(raw)
        if (data["issuer"], data["client"], data["callback"]) != (p.issuer, p.client_id, p.callback):
            raise HTTPException(400, "Login configuration changed")
        try:
            with self._client() as client:
                token = client.fetch_token(p.token_endpoint, code=code, grant_type="authorization_code",
                                           code_verifier=data["verifier"])
            signed = jwt.decode(token["id_token"], p.public_keys, algorithms=["RS256"])
            claims = CodeIDToken(signed.claims, signed.header, options={
                "iss": {"value": p.issuer}, "aud": {"value": p.client_id},
            }, params={"nonce": data["nonce"], "client_id": p.client_id, "access_token": token["access_token"]})
            claims.validate(leeway=0)
            if not isinstance(claims["sub"], str) or not claims["sub"]:
                raise ValueError("Missing subject")
        except Exception:
            # Do not forward provider response bodies, codes or tokens to the caller.
            raise HTTPException(401, "Provider authentication failed") from None
        return issue_after_verification(db, issuer=p.issuer, subject=claims["sub"],
                                        organization_id=data["organization"], role=data["role"])
