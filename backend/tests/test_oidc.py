from os import getenv
from time import time
from urllib.parse import parse_qs, urlsplit

from authlib.oauth2.rfc7636 import create_s256_code_challenge
from fastapi import HTTPException
import httpx2
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey
import pytest
from sqlalchemy import select

from app import identities, sessions
from app.models import OperatorSession
from app.oidc import LoginFlow, Provider

ISSUER = "https://provider.example"
ORIGIN = "https://dashboard.example"


class Store(dict):
    def set(self, key, data, *, nx, ex):
        assert nx and ex == 300 and key not in self
        self[key] = data
        return True

    def getdel(self, key):
        return self.pop(key, None)


@pytest.fixture(scope="module")
def signing_key():
    return RSAKey.generate_key(2048, parameters={"kid": "fixture"})


@pytest.fixture
def provider(signing_key):
    key = RSAKey.import_key(signing_key.as_dict(private=False))
    return Provider(ISSUER, "client", "fixture-only", ISSUER + "/authorize", ISSUER + "/token",
                    ORIGIN, KeySet([key]))


@pytest.fixture
def flow(identity_store, provider, signing_key):
    with identity_store() as db:
        identities.bootstrap_admin(db, organization_id="a", issuer=ISSUER, subject="human")
    overrides = {}
    calls = []

    params = {}

    def exchange(request):
        assert str(request.url) == ISSUER + "/token" and request.method == "POST"
        body = parse_qs(request.content.decode())
        assert body["code"] == ["fixture-code"] and body["redirect_uri"] == [provider.callback]
        assert create_s256_code_challenge(body["code_verifier"][0]) == params["code_challenge"][0]
        calls.append(True)
        now = int(time())
        claims = dict(iss=ISSUER, aud="client", sub="human", nonce=params["nonce"][0], exp=now + 60, iat=now)
        claims.update(overrides)
        token = jwt.encode({"alg": "RS256", "kid": "fixture"}, claims, signing_key)
        return httpx2.Response(200, json={"access_token": "fixture", "token_type": "Bearer", "id_token": token})

    class FixtureFlow(LoginFlow):
        def start(self, organization, role):
            result = super().start(organization, role)
            params.update(parse_qs(urlsplit(result[0]).query))
            assert params["code_challenge_method"] == ["S256"]
            assert params["scope"] == ["openid"]
            return result

    login = FixtureFlow(provider, Store(), transport=httpx2.MockTransport(exchange))
    _, browser = login.start("a", "ADMIN")
    return login, dict(browser=browser, state=params["state"][0], code="fixture-code"), overrides, calls


def test_code_flow_requires_browser_binding_and_consumes_state_once(identity_store, flow):
    login, args, _, calls = flow
    with identity_store() as db:
        for field in ("state", "browser"):
            with pytest.raises(HTTPException):
                login.finish(db, **{**args, field: "x" * 43})
        assert not calls
        secret = login.finish(db, **args)
        with sessions.authorized_session(db, token=secret.token, organization_id="a", role="ADMIN", method="GET") as actor:
            assert actor.startswith("user:")
        with pytest.raises(HTTPException):
            login.finish(db, **args)
        assert len(calls) == 1


@pytest.mark.parametrize("change", [
    {"iss": "https://other.example"}, {"aud": "another"}, {"nonce": "different"},
    {"exp": 1}, {"sub": "not-enrolled"}, {"azp": "another"},
])
def test_invalid_or_unknown_claims_create_no_session(identity_store, flow, change):
    login, args, overrides, calls = flow
    overrides.update(change)
    with identity_store() as db, pytest.raises(HTTPException) as denied:
        login.finish(db, **args)
    assert denied.value.status_code == (403 if "sub" in change else 401)
    assert len(calls) == 1 and not login.store
    with identity_store() as db:
        assert db.scalar(select(OperatorSession.token_digest)) is None


def test_cookie_login_logout_on_isolated_app(identity_store, flow):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.main import app
    from app.oidc_browser import CSRF, SESSION, browser_router

    assert not any(route.path.startswith("/auth/") for route in app.routes if hasattr(route, "path"))
    login, _, _, calls = flow
    isolated = FastAPI()
    isolated.include_router(browser_router(login, identity_store))
    with TestClient(isolated, base_url=ORIGIN, follow_redirects=False) as browser:
        path = "/auth/login?organization=a&role=ADMIN"
        assert browser.post(path).status_code == 403
        assert browser.post(path, headers={"origin": ORIGIN, "authorization": "Bearer test"}).status_code == 400
        redirect = browser.post(path, headers={"origin": ORIGIN})
        assert redirect.status_code == 303
        state = parse_qs(urlsplit(redirect.headers["location"]).query)["state"][0]
        callback = "/auth/callback?code=fixture-code&state=" + state
        assert browser.get(callback + "&state=second").status_code == 400
        assert browser.get(callback + "&iss=https://other.example").status_code == 400
        assert not calls
        response = browser.get(callback)
        assert response.status_code == 303 and response.headers["location"] == ORIGIN + "/"
        assert response.headers["cache-control"] == "no-store"
        cookie = next(c for c in response.headers.get_list("set-cookie") if c.startswith(SESSION + "="))
        assert all(flag in cookie for flag in ["HttpOnly", "Secure", "SameSite=lax", "Path=/"])
        assert "Domain=" not in cookie
        token = browser.cookies[SESSION]
        assert browser.post("/auth/logout", headers={"origin": ORIGIN}).status_code in (401, 403)
        assert browser.post("/auth/logout", headers={
            "origin": ORIGIN, "x-csrf-token": browser.cookies[CSRF],
        }).status_code == 204
        assert SESSION not in browser.cookies and CSRF not in browser.cookies
        with identity_store() as db, pytest.raises(HTTPException):
            with sessions.authorized_session(db, token=token, organization_id="a", role="ADMIN", method="GET"):
                pytest.fail("Logged-out session was accepted")


def test_untrusted_signer_cannot_issue_session(identity_store, flow):
    from dataclasses import replace

    login, args, _, _ = flow
    other = RSAKey.generate_key(2048, parameters={"kid": "fixture"})
    login.provider = replace(login.provider, public_keys=KeySet([RSAKey.import_key(other.as_dict(private=False))]))
    with identity_store() as db, pytest.raises(HTTPException) as denied:
        login.finish(db, **args)
    assert denied.value.status_code == 401
    with identity_store() as db:
        assert db.scalar(select(OperatorSession.token_digest)) is None


@pytest.mark.skipif(not getenv("VERITYGRID_TEST_REDIS_URL"), reason="Requires Redis")
def test_redis_consumes_login_once(identity_store, flow):
    from redis import Redis
    from app.oidc import _transaction_key

    login, _, _, calls = flow
    with Redis.from_url(getenv("VERITYGRID_TEST_REDIS_URL")) as redis, identity_store() as db:
        login.store = redis
        url, browser = login.start("a", "ADMIN")
        state = parse_qs(urlsplit(url).query)["state"][0]
        key = _transaction_key(state, browser)
        assert 0 < redis.ttl(key) <= 300
        login.finish(db, browser=browser, state=state, code="fixture-code")
        assert not redis.exists(key)
        with pytest.raises(HTTPException):
            login.finish(db, browser=browser, state=state, code="fixture-code")
        assert len(calls) == 1
