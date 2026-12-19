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
        assert body["code"] == ["fixture-code"] and body["redirect_uri"] == [login.provider.callback]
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
    from datetime import timedelta
    from app.models import Agent, ApprovalRequest, utcnow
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
        assert response.status_code == 303 and response.headers["location"] == ORIGIN + "/sign-in"
        with identity_store.begin() as db:
            idle = db.scalar(select(OperatorSession.idle_until))
            for org, active in [("a", True), ("a", False), ("b", True)]:
                db.add(Agent(organization_id=org, name="fixture", credential_hash="unused", active=active))
            for org, minutes, status in [("a", 5, "PENDING"), ("b", 5, "PENDING"),
                                         ("a", -5, "PENDING"), ("a", 5, "APPROVED")]:
                db.add(ApprovalRequest(organization_id=org, agent_id="fixture", session_id="fixture",
                                       tool_name="fixture", action_parameters={}, action_fingerprint="x" * 64,
                                       policy_version="1", status=status, expires_at=utcnow() + timedelta(minutes=minutes)))
        summary = browser.get("/auth/session?organization=b&role=REVIEWER")
        assert summary.headers["cache-control"] == "no-store"
        assert summary.json() == {"authenticated": True, "organization": "a", "role": "ADMIN",
                                  "pending": 1, "agents": 1}
        with identity_store() as db:
            assert db.scalar(select(OperatorSession.idle_until)) == idle
        assert browser.get("/auth/session", headers={"authorization": "Bearer other"}).status_code == 400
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


@pytest.fixture
def preview_origin(flow, identity_store, tmp_path):
    """Loopback HTTPS only. Never forward browser credentials to the Next.js server."""
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    import socket
    from threading import Thread
    from time import sleep

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from fastapi import FastAPI
    from fastapi.responses import RedirectResponse, Response
    import httpx
    import uvicorn

    from app.oidc_browser import browser_router

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1)).sign(key, hashes.SHA256()))
    pem = tmp_path / "loopback.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        origin = f"https://127.0.0.1:{port}"
        login = flow[0]
        login.provider = replace(login.provider, origin=origin,
                                 authorization_endpoint=f"https://localhost:{port}/authorize")
        isolated = FastAPI()
        isolated.include_router(browser_router(login, identity_store))

        @isolated.get("/authorize")
        def authorize(state: str):
            return RedirectResponse(login.provider.callback + "?code=fixture-code&state=" + state, 303)

        dashboard = "http://127.0.0.1:" + str(int(getenv("VERITYGRID_BROWSER_DASHBOARD_PORT")))

        @isolated.get("/{path:path}")
        def assets(path: str):
            if path != "sign-in" and not path.startswith("_next/static/"):
                raise HTTPException(404)
            res = httpx.get(dashboard + "/" + path, trust_env=False)
            return Response(res.content, status_code=res.status_code, media_type=res.headers.get("content-type"))

        server = uvicorn.Server(uvicorn.Config(isolated, ssl_certfile=str(pem),
                                               access_log=False, log_level="critical"))
        worker = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(200):
                if server.started or not worker.is_alive():
                    break
                sleep(0.025)
            assert server.started
            yield origin
        finally:
            server.should_exit = True
            worker.join(timeout=5)


@pytest.mark.skipif(not getenv("VERITYGRID_BROWSER_DASHBOARD_PORT"), reason="requires local Next.js and Chrome")
def test_browser_login(preview_origin, identity_store):
    from playwright.sync_api import expect, sync_playwright
    from app.models import OrganizationMembership
    from app.oidc_browser import SESSION, CSRF

    with identity_store.begin() as db:
        user = db.scalar(select(OrganizationMembership.user_id))
        db.add(OrganizationMembership(user_id=user, organization_id="b", role="REVIEWER"))

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        page = browser.new_page(ignore_https_errors=True)
        page.set_default_timeout(10000)
        page.goto(preview_origin + "/sign-in")
        for width, org, role in [(1440, "a", "ADMIN"), (375, "b", "REVIEWER")]:
            page.set_viewport_size({"width": width, "height": 820})
            page.get_by_label("Organization ID").fill(org)
            page.get_by_label("Role").select_option(role)
            page.get_by_text("Continue to sign in").click()
            expect(page.locator("h2")).to_have_text(org)
            assert SESSION not in page.evaluate("document.cookie")
            assert CSRF in page.evaluate("document.cookie")
            page.reload()
            expect(page.get_by_text("Pending approvals")).to_be_visible()
            expect(page.get_by_text("Active agents")).to_have_count(int(role == "ADMIN"))
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if role == "ADMIN":
                page.get_by_text("Sign out", exact=True).click()
                expect(page.get_by_text("Signed out.")).to_be_visible()
            else:
                with identity_store() as db:
                    identities.set_account_active(db, user_id=user, active=False)
                page.get_by_text("Refresh", exact=True).click()
                expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()
            assert not {SESSION, CSRF}.intersection(c["name"] for c in page.context.cookies())
        browser.close()
