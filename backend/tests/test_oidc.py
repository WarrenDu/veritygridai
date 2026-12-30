from dataclasses import replace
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
from app.rate_limit import LoginRateLimiter
from app.oidc import LoginFlow, Provider

ISSUER = "https://provider.example"
ORIGIN = "https://dashboard.example"


class Store(dict):
    def register_script(self, script):
        counts = {}

        def take(*, keys, args):
            key = keys[0]
            counts[key] = counts.get(key, 0) + 1
            return 0 if counts[key] <= args[0] else args[1] * 1000

        return take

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
        def start(self, db, organization, role):
            result = super().start(db, organization, role)
            params.update(parse_qs(urlsplit(result[0]).query))
            assert params["code_challenge_method"] == ["S256"]
            assert params["scope"] == ["openid"]
            return result

    login = FixtureFlow(provider, Store(), transport=httpx2.MockTransport(exchange))
    with identity_store() as db:
        _, browser = login.start(db, "a", "ADMIN")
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


@pytest.mark.parametrize("origin,endpoint", [
    (ORIGIN, ORIGIN + "/authorize"),
    (ORIGIN, "https://DASHBOARD.example:8443/authorize"),
    (ORIGIN, "https://dashboard.example./authorize"),
    ("https://[::1]", "https://[0:0:0:0:0:0:0:1]:8443/authorize"),
    ("https://127.0.0.1", "https://0x7f000001/authorize"),
])
def test_provider_cannot_receive_dashboard_cookies(provider, origin, endpoint):
    with pytest.raises(ValueError):
        replace(provider, origin=origin, authorization_endpoint=endpoint)


@pytest.mark.parametrize("failure", ["timeout", "unavailable"])
def test_provider_outage_spends_state_without_issuing_session(identity_store, flow, failure, caplog):
    caplog.set_level("INFO")
    login, args, _, calls = flow
    original = login.transport

    def offline(request):
        calls.append("offline")
        if failure == "timeout":
            raise httpx2.ReadTimeout("private-provider-detail")
        return httpx2.Response(503, text="private-provider-detail")

    login.transport = httpx2.MockTransport(offline)
    with identity_store() as db:
        with pytest.raises(HTTPException) as failed:
            login.finish(db, **args)
        assert failed.value.status_code == 401 and failed.value.detail == "Provider authentication failed"
        assert db.scalar(select(OperatorSession.token_digest)) is None
        login.transport = original
        with pytest.raises(HTTPException) as replay:
            login.finish(db, **args)
        assert replay.value.status_code == 400 and calls == ["offline"]
    for secret in ("private-provider-detail", args["code"], args["state"], args["browser"], login.provider.client_secret):
        assert secret not in caplog.text
    with identity_store() as db:
        url, browser = login.start(db, "a", "ADMIN")
        state = parse_qs(urlsplit(url).query)["state"][0]
    with identity_store() as db:
        assert login.finish(db, browser=browser, state=state, code=args["code"]).token


def test_preview_protects_errors_and_rejects_callback_redirects(flow):
    from fastapi.testclient import TestClient
    from sqlalchemy.exc import SQLAlchemyError
    from app.oidc_browser import browser_preview

    def offline():
        raise SQLAlchemyError("sensitive-marker")

    login = flow[0]
    preview = browser_preview(login, offline, limiter=LoginRateLimiter(login.store, 10, 60))
    @preview.get("/sign-in")
    def broken_document():
        raise RuntimeError("sensitive-marker")

    with TestClient(preview, base_url=ORIGIN, follow_redirects=False, raise_server_exceptions=False) as client:
        for method, path, code in [
            ("GET", "/sign-in", 500),
            ("GET", "/auth/session", 200),
            ("GET", "/auth/callback/?code=sensitive-marker", 404),
            ("POST", "/auth/callback?code=sensitive-marker", 405),
            ("POST", "/auth/login?organization=sensitive-marker", 400),
            ("POST", "/auth/login?organization=a&role=ADMIN&extra=sensitive-marker", 400),
            ("POST", "/auth/login?organization=a&role=ADMIN", 503),
            ("GET", "/auth/callback?code=sensitive-marker&state=bad", 503),
            ("POST", "/auth/logout", 403),
            ("GET", "/openapi.json", 404),
        ]:
            response = client.request(method, path, headers={"origin": ORIGIN})
            assert response.status_code == code
            assert "location" not in response.headers and "set-cookie" not in response.headers
            assert "sensitive-marker" not in response.text
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["referrer-policy"] == "no-referrer"
            assert response.headers["x-frame-options"] == "DENY"
            assert response.headers["x-content-type-options"] == "nosniff"
            assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        for path in ("/sign-in", "/auth/callback/", "/auth/session"):
            response = client.get(path, headers={"host": "unexpected.example"})
            assert response.status_code == 403 and "location" not in response.headers


def test_cookie_login_logout_on_isolated_app(identity_store, flow):
    from datetime import timedelta
    from app.models import Agent, ApprovalRequest, utcnow
    from fastapi.testclient import TestClient
    from app.main import app
    from app.oidc_browser import CSRF, SESSION, browser_preview

    assert not any(route.path.startswith("/auth/") for route in app.routes if hasattr(route, "path"))
    login, _, _, calls = flow
    isolated = browser_preview(login, identity_store, limiter=LoginRateLimiter(login.store, 10, 60))
    with TestClient(isolated, base_url=ORIGIN, follow_redirects=False) as browser:
        path = "/auth/login?organization=a&role=ADMIN"
        assert browser.post(path).status_code == 403
        assert browser.post(path, headers={"origin": ORIGIN, "authorization": "Bearer test"}).status_code == 400
        for suffix in ("&role=REVIEWER", "&organization=b"):
            assert browser.post(path + suffix, headers={"origin": ORIGIN}).status_code == 400
        assert browser.get("/auth/session", headers={"host": "other.example"}).status_code == 403
        assert browser.get("http://dashboard.example/auth/session").status_code == 403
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
        payload = summary.json()
        assert 0 < payload.pop("expires_in_ms") <= sessions.IDLE.total_seconds() * 1000
        assert payload == {"authenticated": True, "organization": "a", "role": "ADMIN",
                           "pending": 1, "agents": 1, "reviewer_requests": {"items": [], "has_more": False}}
        with identity_store() as db:
            assert db.scalar(select(OperatorSession.idle_until)) == idle
        assert browser.get("/auth/session", headers={"authorization": "Bearer other"}).status_code == 400
        assert response.headers["cache-control"] == "no-store"
        cookie = next(c for c in response.headers.get_list("set-cookie") if c.startswith(SESSION + "="))
        assert all(flag in cookie for flag in ["HttpOnly", "Secure", "SameSite=lax", "Path=/"])
        assert "Domain=" not in cookie
        token = browser.cookies[SESSION]
        csrf = browser.cookies[CSRF]
        for key, value in ((SESSION, token), (CSRF, csrf)):
            for bad in [f"{key}=other; {key}={value}", f"{key}={value}; {key}=other"]:
                assert browser.get("/auth/session", headers={"cookie": bad}).status_code == 400
        for headers in [
            [("origin", ORIGIN), ("x-csrf-token", csrf), ("x-csrf-token", "other")],
            [("origin", ORIGIN), ("x-csrf-token", csrf), ("cookie", f"{SESSION}={token}; {CSRF}=other")],
        ]:
            assert browser.post("/auth/logout", headers=headers).status_code == 403
        assert browser.get("/auth/session").json()["authenticated"] is True
        assert browser.post("/auth/logout", headers={"origin": ORIGIN}).status_code in (401, 403)
        assert browser.post("/auth/logout", headers={
            "origin": ORIGIN, "x-csrf-token": browser.cookies[CSRF],
        }).status_code == 204
        assert SESSION not in browser.cookies and CSRF not in browser.cookies
        with identity_store() as db, pytest.raises(HTTPException):
            with sessions.authorized_session(db, token=token, organization_id="a", role="ADMIN", method="GET"):
                pytest.fail("Logged-out session was accepted")


def test_logout_invalidates_saved_cookies_on_both_gateways(identity_store, flow):
    from fastapi.testclient import TestClient
    from app.oidc_browser import CSRF, SESSION, browser_preview

    login, args, _, _ = flow
    with identity_store() as db:
        session = login.finish(db, **args)

    def gateway():
        app = browser_preview(login, identity_store, limiter=LoginRateLimiter(login.store, 10, 60))
        return TestClient(app, base_url=ORIGIN, follow_redirects=False)

    def restore(client):
        for name, value in ((SESSION, session.token), (CSRF, session.csrf)):
            client.cookies.set(name, value, domain=urlsplit(ORIGIN).hostname, path="/")

    with gateway() as first, gateway() as second:
        for client in (first, second):
            restore(client)
            assert client.get("/auth/session").json()["authenticated"] is True
        response = first.post("/auth/logout", headers={"origin": ORIGIN, "x-csrf-token": session.csrf})
        assert response.status_code == 204
        assert SESSION not in first.cookies and CSRF not in first.cookies
        restore(first)
        for client in (second, first):
            response = client.get("/auth/session")
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            assert response.json() == {"authenticated": False, "expired": True}
            assert SESSION not in client.cookies and CSRF not in client.cookies


def test_private_reviewer_decisions(identity_store, flow):
    import json
    from fastapi.testclient import TestClient
    from app.models import AuditRecord, OrganizationMembership, PendingReviewer, UserIdentity
    from app.oidc_browser import CSRF, SESSION, browser_preview
    from app.reviewers import stage

    login, args, _, _ = flow
    with identity_store() as db:
        admin = login.finish(db, **args)
        candidate = stage(db, organization_id="a", issuer=ISSUER, subject="private-candidate")
    # Requests staged before issuer enforcement must still be rejectable.
    with identity_store.begin() as db:
        legacy = PendingReviewer(organization_id="a", issuer="https://other.example", subject="private-candidate")
        db.add(legacy)
        db.flush()
        other = legacy.id
    isolated = browser_preview(login, identity_store, limiter=LoginRateLimiter(login.store, 12, 60))
    path = "/auth/reviewers/decision"
    headers = {"origin": ORIGIN, "x-csrf-token": admin.csrf}
    approval = dict(organization="a", request_id=candidate, decision="approve", subject="private-candidate")
    rejection = dict(organization="a", request_id=other, decision="reject")
    with TestClient(isolated, base_url=ORIGIN) as browser:
        browser.cookies.update({SESSION: admin.token, CSRF: admin.csrf})
        for bad, code in [
            ({"origin": ORIGIN}, 403), ({**headers, "origin": "https://evil.example"}, 403),
            ({**headers, "authorization": "Bearer mixed"}, 400),
            ([*headers.items(), ("x-csrf-token", admin.csrf)], 403),
        ]:
            assert browser.post(path, headers=bad, json=approval).status_code == code
        for changes, code in [
            ({"role": "ADMIN"}, 400), ({"subject": None}, 400), ({"decision": "reject"}, 400),
            ({"organization": "b"}, 403), ({"request_id": other}, 404), ({"subject": "PRIVATE-candidate"}, 404),
        ]:
            response = browser.post(path, headers=headers, json={**approval, **changes})
            assert response.status_code == code and response.headers["cache-control"] == "no-store"
            assert "candidate" not in response.text
        duplicate = b'{"decision":"reject",' + json.dumps(approval).encode()[1:]
        for body, code in [(duplicate, 400), (b"x" * 4097, 413)]:
            assert browser.post(path, headers={**headers, "content-type": "application/json"},
                                content=body).status_code == code
        response = browser.post(path, headers=headers, json=approval)
        assert response.status_code == 204 and not response.content
        assert browser.post(path, headers=headers, json=approval).status_code == 404
        with identity_store() as db:
            reviewer = sessions.issue_after_verification(db, generation=2, organization_id="a", role="REVIEWER",
                                                         issuer=ISSUER, subject="private-candidate")
        browser.cookies.update({SESSION: reviewer.token, CSRF: reviewer.csrf})
        assert browser.post(path, headers={**headers, "x-csrf-token": reviewer.csrf}, json=rejection).status_code == 403
        browser.cookies.update({SESSION: admin.token, CSRF: admin.csrf})
        assert browser.post(path, headers=headers, json=rejection).status_code == 204
        assert browser.post(path, headers=headers, json=rejection).status_code == 429
        assert browser.get("/auth/session").json()["reviewer_requests"]["items"] == []
    with identity_store() as db:
        user = db.scalars(select(UserIdentity).where(UserIdentity.subject == "private-candidate")).one()
        assert user.issuer == ISSUER
        assert db.scalars(select(OrganizationMembership.role).where(OrganizationMembership.user_id == user.id)).one() == "REVIEWER"
        assert "private-candidate" not in str(db.scalars(select(AuditRecord.payload)).all())


def test_private_disable_is_scoped_and_single_use(identity_store, flow):
    from fastapi.testclient import TestClient
    from app.models import AuditRecord, OrganizationMembership, UserIdentity
    from app.oidc_browser import CSRF, SESSION, browser_preview
    from app.reviewers import decide, stage

    login, args, _, _ = flow
    with identity_store() as db:
        admin = login.finish(db, **args)
        staged = stage(db, organization_id="a", issuer=ISSUER, subject="candidate")
        uid = decide(db, token=admin.token, proof=sessions.MutationProof(admin.csrf, ORIGIN, ORIGIN),
                     organization_id="a", request_id=staged, approve=True, verified_identity=(ISSUER, "candidate"))
    with identity_store.begin() as db:
        owner = db.scalar(select(UserIdentity.id).where(UserIdentity.subject == "human"))
        db.add(OrganizationMembership(organization_id="b", user_id=uid, role="REVIEWER"))
    with identity_store() as db:
        first, second, other = [
            sessions.issue_after_verification(db, generation=generation, organization_id=org, role="REVIEWER",
                                              issuer=ISSUER, subject="candidate")
            for org, generation in [("a", 2), ("a", 2), ("b", 0)]
        ]
    isolated = browser_preview(login, identity_store, limiter=LoginRateLimiter(login.store, 10, 60))
    path = "/auth/reviewers/disable"
    headers = {"origin": ORIGIN, "x-csrf-token": admin.csrf}
    payload = dict(organization="a", user_id=uid, decision="disable")
    with TestClient(isolated, base_url=ORIGIN) as browser:
        browser.cookies.update({SESSION: first.token, CSRF: first.csrf})
        assert browser.post(path, headers={**headers, "x-csrf-token": first.csrf}, json=payload).status_code == 403
        browser.cookies.update({SESSION: admin.token, CSRF: admin.csrf})
        assert browser.post(path, headers={"origin": ORIGIN}, json=payload).status_code == 403
        assert browser.post(path, headers={**headers, "origin": ISSUER}, json=payload).status_code == 403
        assert browser.post("/auth/reviewers/decision", headers=headers, json=payload).status_code == 400
        for changes, code in [
            ({"organization": "b"}, 403), ({"user_id": owner}, 404), ({"decision": "reject"}, 400),
            ({"user_id": "invalid"}, 400), ({"role": "ADMIN"}, 400), ({"request_id": staged}, 400),
        ]:
            result = browser.post(path, headers=headers, json={**payload, **changes})
            assert result.status_code == code and result.headers["cache-control"] == "no-store"
            assert uid not in result.text
        response = browser.post(path, headers=headers, json=payload)
        assert response.status_code == 204 and not response.content
        assert browser.post(path, headers=headers, json=payload).status_code == 404
        for secret, active in [(first, False), (second, False), (other, True), (admin, True)]:
            browser.cookies.update({SESSION: secret.token, CSRF: secret.csrf})
            assert browser.get("/auth/session").json()["authenticated"] is active
    with identity_store() as db:
        events = db.scalars(select(AuditRecord.payload)).all()
        assert [e for e in events if e["event"] == "reviewer_disabled"] == [
            dict(event="reviewer_disabled", user_id=uid, operator_id="user:" + owner, revoked_count=2)
        ]


def test_untrusted_signer_cannot_issue_session(identity_store, flow):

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
        with identity_store() as reader:
            url, browser = login.start(reader, "a", "ADMIN")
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
    from datetime import datetime, timedelta, timezone
    from io import StringIO
    from ipaddress import ip_address
    import socket
    from threading import Thread
    from time import sleep

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from fastapi.responses import RedirectResponse, Response
    import httpx
    import uvicorn
    from app.server import server_options

    from app.oidc_browser import browser_preview

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([
                x509.IPAddress(ip_address("127.0.0.1")), x509.DNSName("localhost"),
            ]), critical=False).sign(key, hashes.SHA256()))
    (tmp_path / "ca.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    pem = tmp_path / "loopback.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))

    from contextlib import ExitStack
    from redis import Redis

    with ExitStack() as resources, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        origin = f"https://127.0.0.1:{port}"
        login = flow[0]
        if redis_url := getenv("VERITYGRID_BROWSER_REDIS_URL"):
            login.store = resources.enter_context(Redis.from_url(redis_url, socket_timeout=5))
            login.store.ping()
        login.provider = replace(login.provider, origin=origin,
                                 authorization_endpoint=f"https://localhost:{port}/authorize")
        isolated = browser_preview(login, identity_store, limiter=LoginRateLimiter(login.store, 10, 60))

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

        options = server_options()
        access = StringIO()
        options["log_config"]["handlers"]["access"]["stream"] = access
        options["log_config"]["handlers"]["default"]["stream"] = StringIO()
        server = uvicorn.Server(uvicorn.Config(isolated, ssl_certfile=str(pem), **options))
        worker = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(200):
                if server.started or not worker.is_alive():
                    break
                sleep(0.025)
            assert server.started
            yield origin
            logs = access.getvalue()
            assert "private-candidate" not in logs
            assert "GET /auth/callback HTTP/" in logs
            assert "fixture-code" not in logs and "state=" not in logs and "nonce=" not in logs
        finally:
            server.should_exit = True
            worker.join(timeout=5)


@pytest.mark.skipif(not getenv("VERITYGRID_BROWSER_DASHBOARD_PORT"), reason="requires local Next.js and Chrome")
def test_browser_login(preview_origin, identity_store, tmp_path, signing_key, monkeypatch):
    from base64 import b64encode
    from hashlib import sha256
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from app.session_recovery import recover, verify_recovery
    import json
    from app import oidc_preflight
    from datetime import timedelta
    from time import sleep
    from app.models import utcnow
    from playwright.sync_api import expect, sync_playwright
    from app.models import OrganizationMembership
    from app.oidc_browser import SESSION, CSRF

    config = tmp_path / "dashboard.json"
    config.write_text(json.dumps(dict(
        issuer=ISSUER, origin=preview_origin, client_id="client", authorization_endpoint=ISSUER + "/authorize",
        token_endpoint=ISSUER + "/token", jwks_uri=ISSUER + "/keys", trusted_proxy_ips=[],
        signing_keys=[signing_key.as_dict(private=False)], requests_per_window=10, window_seconds=60,
    )))
    oidc_preflight.main([str(config), "--check-dashboard", "--ca-file", str(tmp_path / "ca.pem")])

    with identity_store.begin() as db:
        user = db.scalar(select(OrganizationMembership.user_id))
        db.add(OrganizationMembership(user_id=user, organization_id="b", role="REVIEWER"))

    from app.reviewers import stage
    with identity_store() as db:
        request_id = stage(db, organization_id="a", issuer=ISSUER, subject="private-candidate")

    certificate = x509.load_pem_x509_certificate((tmp_path / "ca.pem").read_bytes())
    spki = certificate.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    pin = b64encode(sha256(spki).digest()).decode("ascii")
    # Playwright's request client runs in Node, outside Chrome's certificate policy.
    monkeypatch.setenv("NODE_EXTRA_CA_CERTS", str(tmp_path / "ca.pem"))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", args=["--ignore-certificate-errors-spki-list=" + pin])
        context = browser.new_context()
        page = context.new_page()
        page.set_default_timeout(10000)
        document = page.goto(preview_origin + "/sign-in")
        assert document.headers["referrer-policy"] == "same-origin"
        assert document.headers["cache-control"] == "no-store"
        assert document.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in document.headers["content-security-policy"]
        cases = [(1440, "a", "ADMIN", "logout"), (375, "b", "REVIEWER", "recovery"),
                 (375, "b", "REVIEWER", "expiry"),
                 (375, "b", "REVIEWER", "disabled")]
        for width, org, role, scenario in cases:
            page.set_viewport_size({"width": width, "height": 820})
            page.get_by_label("Organization ID").fill(org)
            page.get_by_label("Role").select_option(role)
            with page.expect_request(lambda req: urlsplit(req.url).path == "/authorize") as authorization:
                page.get_by_text("Continue to sign in").click()
            provider_headers = authorization.value.all_headers()
            assert "__Host-vg-" not in provider_headers.get("cookie", "")
            assert "referer" not in provider_headers
            expect(page.locator("h2")).to_have_text(org)
            assert SESSION not in page.evaluate("document.cookie")
            assert CSRF in page.evaluate("document.cookie")
            page.reload()
            expect(page.get_by_text("Pending approvals")).to_be_visible()
            expect(page.get_by_text("Active agents")).to_have_count(int(role == "ADMIN"))
            expect(page.get_by_text(request_id, exact=True)).to_have_count(int(role == "ADMIN"))
            expect(page.get_by_text("Pending reviewer requests")).to_have_count(int(role == "ADMIN"))
            summary = page.request.get(preview_origin + "/auth/session").json()
            assert ("reviewer_requests" in summary) == (role == "ADMIN")
            assert "private-candidate" not in str(summary)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            expect(page.get_by_label("Reviewer user ID")).to_have_count(int(role == "ADMIN"))
            if scenario == "logout":
                page.set_viewport_size({"width": 375, "height": 820})
                expect(page.get_by_text(request_id, exact=True)).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.get_by_role("button", name="Approve", exact=True).click()
                page.get_by_label("Provider subject").fill("wrong")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.get_by_text("Confirm approval").click()
                expect(page.get_by_text("Request unavailable", exact=False)).to_be_visible()
                page.get_by_role("button", name="Approve", exact=True).click()
                expect(page.get_by_label("Provider subject")).to_have_value("")
                page.get_by_label("Provider subject").fill("private-candidate")
                page.get_by_text("Confirm approval").click()
                expect(page.get_by_text("Reviewer access granted.")).to_be_visible()
                expect(page.get_by_text("No pending requests.")).to_be_visible()
                from app.models import UserIdentity
                with identity_store() as db:
                    uid = db.scalar(select(UserIdentity.id).where(UserIdentity.subject == "private-candidate"))
                for action in ("Cancel", "Confirm disablement"):
                    page.get_by_label("Reviewer user ID").fill(uid)
                    page.get_by_text("Review disablement", exact=True).click()
                    expect(page.get_by_text(uid, exact=True)).to_be_visible()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    page.get_by_text(action, exact=True).click()
                expect(page.get_by_text("Reviewer disabled.", exact=False)).to_be_visible()
                with identity_store() as db:
                    stage(db, organization_id="a", issuer=ISSUER, subject="second-candidate")
                page.get_by_text("Refresh", exact=True).click()
                page.get_by_text("Reject", exact=True).click()
                page.get_by_text("Cancel", exact=True).click()
                page.get_by_text("Reject", exact=True).click()
                page.get_by_text("Confirm rejection").click()
                expect(page.get_by_text("Request rejected.")).to_be_visible()
                with identity_store() as db:
                    stage(db, organization_id="a", issuer=ISSUER, subject="lost-response")
                page.get_by_text("Refresh", exact=True).click()
                page.get_by_text("Reject", exact=True).click()
                attempts = []

                def lose_response(route):
                    attempts.append(route.fetch().status)
                    route.abort()

                page.route("**/auth/reviewers/decision", lose_response)
                page.get_by_text("Confirm rejection").click()
                expect(page.get_by_text("Decision could not be confirmed.", exact=False)).to_be_visible()
                expect(page.get_by_text("No pending requests.")).to_be_visible()
                assert attempts == [204]
                page.unroute("**/auth/reviewers/decision", lose_response)
                page.set_viewport_size({"width": width, "height": 820})
                peer = page.context.new_page()
                peer.goto(preview_origin + "/sign-in")
                expect(peer.get_by_text("Active agents")).to_be_visible()
                page.route("**/auth/logout", lambda route: route.fulfill(status=503), times=1)
                page.get_by_text("Sign out", exact=True).click()
                expect(page.get_by_text("Sign-out could not be confirmed.", exact=False)).to_be_visible()
                expect(page.get_by_text("Active agents")).to_have_count(0)
                expect(peer.get_by_text("Active agents")).to_be_visible()
                page.get_by_text("Check session", exact=True).click()
                page.get_by_text("Sign out", exact=True).click()
                expect(page.get_by_text("Signed out.")).to_be_visible()
                expect(peer.get_by_label("Organization ID")).to_be_visible()
                expect(peer.get_by_text("Active agents")).to_have_count(0)
                peer.close()
            elif scenario == "recovery":
                with identity_store() as db:
                    _, revoked, receipt = recover(db, organization_id=org, apply=True)
                    assert revoked == 1
                    assert verify_recovery(db, organization_id=org, recovery_id=receipt) == 1
                page.get_by_text("Refresh", exact=True).click()
                expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()
                expect(page.get_by_text("Pending approvals")).to_have_count(0)
            elif scenario == "expiry":
                with identity_store.begin() as db:
                    row = db.scalars(select(OperatorSession).where(
                        OperatorSession.organization_id == org, OperatorSession.revoked_at.is_(None),
                    )).one()
                    row.idle_until = utcnow() + timedelta(seconds=2)
                with page.expect_response(preview_origin + "/auth/session"):
                    page.get_by_text("Refresh", exact=True).click()
                expect(page.get_by_text("Pending approvals")).to_be_visible()
                # Simulate an in-flight response crossing the deadline. The UI must
                # still wait for an authoritative cookie-clearing response.
                def delayed_summary(route):
                    sleep(0.05)
                    route.fulfill(json={"authenticated": True, "organization": org, "role": role,
                                        "pending": 999, "expires_in_ms": 1})

                page.route("**/auth/session", delayed_summary, times=1)
                # No navigation or interaction should be necessary at the server deadline.
                expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible(timeout=8000)
                expect(page.get_by_text("Pending approvals")).to_have_count(0)
            else:
                with identity_store() as db:
                    identities.set_account_active(db, user_id=user, active=False)
                page.get_by_text("Refresh", exact=True).click()
                expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()
            assert not {SESSION, CSRF}.intersection(c["name"] for c in page.context.cookies())
        # Each successful redirect consumed callback quota on this loopback peer.
        available = 10 - len(cases)
        for index in range(available + 1):
            result = page.request.get(preview_origin + "/auth/callback",
                                      headers={"X-Forwarded-For": f"192.0.2.{index + 1}"})
            assert result.status == (400 if index < available else 429)
            assert result.headers["referrer-policy"] == "no-referrer"
            assert result.headers["cache-control"] == "no-store"
        browser.close()


@pytest.mark.parametrize("changes", [
    {"origin": "https://dashboard.example/path"}, {"issuer": "http://provider.example"},
    {"token_endpoint": "https://provider.example:99999/token"},
    {"authorization_endpoint": "https://user@provider.example/authorize"},
    {"client_id": " "}, {"client_secret": " "}, {"public_keys": KeySet([])},
])
def test_invalid_provider_settings_fail_closed(provider, changes):
    with pytest.raises(ValueError):
        replace(provider, **changes)


def test_signing_key_rollover_and_retirement(provider, signing_key):
    from joserfc.errors import JoseError

    new = RSAKey.generate_key(2048, parameters={"kid": "next"})
    public = RSAKey.import_key(new.as_dict(private=False))
    old = provider.public_keys.keys[0]
    with pytest.raises(ValueError):
        replace(provider, public_keys=KeySet([new]))
    with pytest.raises(ValueError):
        replace(provider, public_keys=KeySet([old, old]))
    with pytest.raises(ValueError):
        replace(provider, public_keys=KeySet([RSAKey.import_key({**old.as_dict(), "use": "enc"})]))

    overlap = replace(provider, public_keys=KeySet([old, public]))
    retired = replace(provider, public_keys=KeySet([public]))
    before = jwt.encode({"alg": "RS256", "kid": "fixture"}, {"sub": "human"}, signing_key)
    after = jwt.encode({"alg": "RS256", "kid": "next"}, {"sub": "human"}, new)
    assert overlap.verify_signature(before).claims["sub"] == "human"
    assert overlap.verify_signature(after).claims["sub"] == "human"
    assert retired.verify_signature(after).claims["sub"] == "human"
    retired.public_keys.keys.append(old)
    with pytest.raises(JoseError):
        retired.verify_signature(before)


def test_endpoint_change_consumes_transaction_without_sending_code(flow, identity_store):
    login, args, _, calls = flow
    login.provider = replace(login.provider, token_endpoint=ISSUER + "/replacement")
    with identity_store() as db, pytest.raises(HTTPException) as rejected:
        login.finish(db, **args)
    assert rejected.value.status_code == 400
    assert not calls and not login.store


def test_login_quotas_separate_callback_ignore_forwarded_headers_and_fail_closed(identity_store, flow):
    from fastapi.testclient import TestClient
    from redis.exceptions import ConnectionError
    from app.oidc_browser import browser_preview

    login, _, _, calls = flow
    limiter = LoginRateLimiter(login.store, 1, 60)
    isolated = browser_preview(login, identity_store, limiter=limiter)
    with TestClient(isolated, base_url=ORIGIN, follow_redirects=False) as browser:
        path = "/auth/login?organization=a&role=ADMIN"
        first = browser.post(path, headers={"origin": ORIGIN})
        assert first.status_code == 303
        second = browser.post(path, headers={"origin": ORIGIN, "x-forwarded-for": "192.0.2.1"})
        assert second.status_code == 429 and second.headers["retry-after"] == "60"
        assert second.headers["cache-control"] == "no-store"
        invalid = browser.get("/auth/callback?code=fixture-code")
        assert invalid.status_code == 400 and "fixture-code" not in invalid.text
        assert invalid.headers["referrer-policy"] == "no-referrer"
        state = parse_qs(urlsplit(first.headers["location"]).query)["state"][0]
        response = browser.get("/auth/callback?code=fixture-code&state=" + state)
        assert response.status_code == 429 and not calls
        assert "fixture-code" not in response.text and state not in response.text

        def offline(**kwargs):
            raise ConnectionError("offline")

        limiter.take_request = offline
        assert browser.post(path, headers={"origin": ORIGIN}).status_code == 503
        assert browser.get("/auth/callback").status_code == 503
        assert browser.get("/auth/session").status_code == 200


@pytest.mark.parametrize("grant", ["bootstrap", "activate"])
def test_new_access_requires_login_started_after_grant(identity_store, flow, grant):
    from app.models import OrganizationMembership, UserIdentity

    login, _, claims, _ = flow
    claims["sub"] = "new-admin"
    if grant == "activate":
        with identity_store.begin() as db:
            user = UserIdentity(issuer=ISSUER, subject=claims["sub"])
            db.add(user)
            db.flush()
            uid = user.id
            db.add(OrganizationMembership(organization_id="b", user_id=uid, role="ADMIN"))

    def start():
        with identity_store() as db:
            url, browser = login.start(db, "b", "ADMIN")
        return dict(browser=browser, state=parse_qs(urlsplit(url).query)["state"][0], code="fixture-code")

    pending = start()
    with identity_store() as db:
        if grant == "bootstrap":
            identities.bootstrap_admin(db, organization_id="b", issuer=ISSUER, subject=claims["sub"])
        else:
            identities.set_account_active(db, user_id=uid, active=True)
    with identity_store() as db, pytest.raises(HTTPException) as denied:
        login.finish(db, **pending)
    assert denied.value.status_code == 401
    with identity_store() as db:
        assert db.scalar(select(OperatorSession.token_digest)) is None
    fresh = start()
    with identity_store() as db:
        assert login.finish(db, **fresh).token


@pytest.mark.parametrize("action", ["logout", "recovery"])
def test_two_gateways_reject_revoked_session_and_replayed_callback(identity_store, flow, action):
    from fastapi.testclient import TestClient
    from app.oidc_browser import CSRF, FLOW, SESSION, browser_preview
    from app.session_recovery import recover

    login, _, _, calls = flow
    replica = LoginFlow(login.provider, login.store, transport=login.transport)

    def gateway(worker):
        preview = browser_preview(worker, identity_store, limiter=LoginRateLimiter(worker.store, 10, 60))
        return TestClient(preview, base_url=ORIGIN, follow_redirects=False)

    with gateway(login) as first, gateway(replica) as second:
        start = first.post("/auth/login?organization=a&role=ADMIN", headers={"origin": ORIGIN})
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        params = {"code": "fixture-code", "state": state}
        second.cookies.update({FLOW: first.cookies[FLOW]})
        assert second.get("/auth/callback", params=params).status_code == 303
        assert first.get("/auth/callback", params=params).status_code == 400
        assert len(calls) == 1
        token, csrf = second.cookies[SESSION], second.cookies[CSRF]
        assert token != first.cookies[FLOW] and token != csrf
        first.cookies.update({SESSION: token, CSRF: csrf})
        assert first.get("/auth/session").json()["authenticated"]
        headers = {"origin": ORIGIN, "x-csrf-token": csrf}
        if action == "logout":
            assert first.post("/auth/logout", headers=headers).status_code == 204
        else:
            with identity_store() as db:
                assert recover(db, organization_id="a", apply=True)[:2] == (1, 1)
        assert second.post("/auth/logout", headers=headers).status_code == 401
        assert second.get("/auth/session").json() == {"authenticated": False, "expired": True}
        assert SESSION not in second.cookies and CSRF not in second.cookies


def test_browser_recovery_clears_revoked_cookies_and_allows_fresh_login(identity_store, flow):
    from fastapi.testclient import TestClient
    from app.oidc_browser import CSRF, FLOW, SESSION, browser_preview
    from app.session_recovery import recover, verify_recovery

    login = flow[0]
    preview = browser_preview(login, identity_store, limiter=LoginRateLimiter(login.store, 10, 60))
    with TestClient(preview, base_url=ORIGIN, follow_redirects=False) as browser:
        def sign_in():
            start = browser.post("/auth/login?organization=a&role=ADMIN", headers={"origin": ORIGIN})
            state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
            callback = browser.get("/auth/callback", params={"state": state, "code": "fixture-code"})
            assert callback.status_code == 303 and FLOW not in browser.cookies
            cookies = {c.name: c for c in browser.cookies.jar}
            for name in (SESSION, CSRF):
                cookie = cookies[name]
                assert cookie.secure and cookie.path == "/" and not cookie.domain_specified
                assert cookie.has_nonstandard_attr("HttpOnly") == (name == SESSION)
                assert cookie.get_nonstandard_attr("SameSite") == "lax"
            return browser.cookies[SESSION], browser.cookies[CSRF]

        token, csrf = sign_in()
        with identity_store() as db:
            _, count, receipt = recover(db, organization_id="a", apply=True)
            assert count == 1 and verify_recovery(db, organization_id="a", recovery_id=receipt) == 1
        headers = {"origin": ORIGIN, "x-csrf-token": csrf}
        assert browser.post("/auth/logout", headers=headers).status_code == 401
        assert browser.get("/auth/session").json() == {"authenticated": False, "expired": True}
        assert SESSION not in browser.cookies and CSRF not in browser.cookies
        fresh, proof = sign_in()
        assert fresh != token and proof != csrf
        assert browser.post("/auth/logout", headers=headers).status_code == 403
        assert browser.get("/auth/session").json()["authenticated"] is True


def test_recovery_blocks_inflight_callback_and_permits_fresh_login(identity_store, flow):
    from app.session_recovery import recover

    login, args, _, calls = flow
    with identity_store() as db:
        _, count, recovery_id = recover(db, organization_id="a", apply=True)
        assert count == 0 and recovery_id
        with pytest.raises(HTTPException) as denied:
            login.finish(db, **args)
        assert denied.value.status_code == 401 and len(calls) == 1
        assert db.scalar(select(OperatorSession)) is None
    with identity_store() as db:
        url, binding = login.start(db, "a", "ADMIN")
    with identity_store() as db:
        secret = login.finish(db, browser=binding, state=parse_qs(urlsplit(url).query)["state"][0],
                              code="fixture-code")
        with sessions.session_scope(db, secret.token) as scope:
            assert scope[:2] == ("a", "ADMIN")
