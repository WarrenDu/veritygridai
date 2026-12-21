"""Single-provider OIDC integration for review. No routes installed on the gateway."""
from dataclasses import dataclass, field
from hashlib import sha256
from ipaddress import ip_address
import json
import re
from secrets import token_urlsafe
from urllib.parse import urlsplit

from authlib.integrations.httpx_client import OAuth2Client
from authlib.oidc.core import CodeIDToken
from fastapi import HTTPException
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey
from sqlalchemy.orm import Session

from .sessions import SessionSecrets, issue_after_verification, login_generation

LOGIN_TTL = 300


def validate_endpoint(value: str) -> None:
    if not isinstance(value, str) or not value.isascii():
        raise ValueError("Expected an ASCII HTTPS provider URL")
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.port == 0 or url.netloc.endswith(":") or "%" in url.netloc
            or "#" in value or "?" in value or chr(92) in value or not value.isprintable()
            or any(c.isspace() for c in value)):
        raise ValueError("Expected a fixed HTTPS provider URL")


def validate_browser_hosts(origin: str, authorization_endpoint: str) -> None:
    """Host-only cookies cross ports. Keep the browser-facing provider separate."""

    def cookie_host(url):
        host = urlsplit(url).hostname.rstrip(".")
        try:
            return ip_address(host)
        except ValueError:
            # Browsers also interpret short, hexadecimal and octal IPv4 spellings.
            if not host or re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]*)", host.split(".")[-1]):
                raise ValueError("Expected a canonical browser host")
            return host

    if cookie_host(origin) == cookie_host(authorization_endpoint):
        raise ValueError("Dashboard and authorization endpoint require distinct hosts")


def pin_keys(public_keys: KeySet) -> KeySet:
    # Pin a snapshot so changes to the supplied JWKS cannot silently expand trust.
    if not isinstance(public_keys, KeySet) or not public_keys:
        raise ValueError("Expected trusted provider signing keys")
    pinned = {}
    for key in public_keys:
        if (not isinstance(key, RSAKey) or key.is_private or key.public_key.key_size < 2048
                or not isinstance(key.kid, str) or not key.kid.strip() or key.kid in pinned
                or key.get("alg", "RS256") != "RS256" or key.get("use", "sig") != "sig"
                or key.get("key_ops", ["verify"]) != ["verify"]):
            raise ValueError("Expected unique public RS256 verification keys")
        pinned[key.kid] = RSAKey.import_key(key.as_dict(private=False))
    return KeySet(list(pinned.values()))


@dataclass(frozen=True, repr=False)
class Provider:
    issuer: str
    client_id: str
    client_secret: str
    authorization_endpoint: str
    token_endpoint: str
    origin: str
    public_keys: KeySet
    _verification_keys: KeySet = field(init=False, compare=False)

    def __post_init__(self):
        for value in (self.issuer, self.authorization_endpoint, self.token_endpoint, self.origin):
            validate_endpoint(value)
        if (self.origin != "https://" + urlsplit(self.origin).netloc
                or any(not isinstance(v, str) or not v.strip() or not v.isprintable()
                       for v in (self.client_id, self.client_secret))):
            raise ValueError("Invalid client configuration")

        validate_browser_hosts(self.origin, self.authorization_endpoint)
        object.__setattr__(self, "_verification_keys", pin_keys(self.public_keys))

    def verify_signature(self, token):
        signed = jwt.decode(token, self._verification_keys, algorithms=["RS256"])
        if not isinstance(signed.header.get("kid"), str) or not signed.header["kid"].strip():
            raise ValueError("Missing signing key identifier")
        return signed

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

    def start(self, db: Session, organization: str, role: str) -> tuple[str, str]:
        if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,35}", organization) or role not in ("ADMIN", "REVIEWER"):
            raise HTTPException(400, "Invalid organization or role")
        generation = login_generation(db, organization)
        browser, state, nonce, verifier = (token_urlsafe(32) for _ in range(4))
        p = self.provider
        with self._client() as client:
            url, _ = client.create_authorization_url(p.authorization_endpoint, state=state,
                                                     nonce=nonce, code_verifier=verifier)
        data = dict(generation=generation, issuer=p.issuer, client=p.client_id, callback=p.callback, nonce=nonce,
                    authorize=p.authorization_endpoint, token=p.token_endpoint,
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
        if type(data.get("generation")) is not int:
            raise HTTPException(400, "Login expired")
        if (data["issuer"], data["client"], data["callback"], data.get("authorize"), data.get("token")) != (
                p.issuer, p.client_id, p.callback, p.authorization_endpoint, p.token_endpoint):
            raise HTTPException(400, "Login configuration changed")
        try:
            with self._client() as client:
                token = client.fetch_token(p.token_endpoint, code=code, grant_type="authorization_code",
                                           code_verifier=data["verifier"])
            signed = p.verify_signature(token["id_token"])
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
                                        generation=data["generation"], organization_id=data["organization"],
                                        role=data["role"])
