"""Loopback-only demo application. Run in a new directory with a disposable database."""
from dataclasses import replace
from datetime import timedelta
import json
import os
from pathlib import Path
import signal
import ssl
import sys

import httpx
import httpx2
from fastapi import FastAPI, HTTPException, Response
from joserfc.jwk import KeySet
from redis import Redis
import uvicorn

from app.audit import verify_audit_chain
from app.db import SessionLocal
from app.identities import bootstrap_admin
from app.models import AuditRecord, OperatorSession, Organization, OrganizationMembership, utcnow
from app.oidc import LoginFlow, Provider
from app.oidc_browser import browser_router
from app.rate_limit import LoginRateLimiter
from app.server import server_options

ISSUER = "https://localhost:18443/realms/rehearsal"
ORIGIN = "https://127.0.0.1:18444"
PROTOCOL = ISSUER + "/protocol/openid-connect"


def main():
    if os.environ.get("VERITYGRID_DATABASE_URL") != "sqlite:///rehearsal.db":
        raise RuntimeError("A disposable rehearsal database is required")
    if sys.argv[1:] == ["--age-sessions"]:
        # Only the disposable database is modified. Never alter a system clock.
        with SessionLocal.begin() as db:
            active = db.query(OperatorSession).filter_by(revoked_at=None)
            idle = active.filter_by(organization_id="alpha").one()
            absolute = active.filter_by(organization_id="beta").one()
            now = utcnow()
            idle.issued_at = now - timedelta(minutes=31)
            idle.idle_until = now - timedelta(minutes=1)
            idle.expires_at = idle.issued_at + timedelta(hours=8)
            absolute.issued_at = now - timedelta(hours=8, seconds=5)
            absolute.expires_at = absolute.issued_at + timedelta(hours=8)
            absolute.idle_until = absolute.expires_at
        return
    if sys.argv[1:] == ["--verify"]:
        with SessionLocal() as db:
            for org, expected in (("alpha", [1, 1]), ("beta", [2])):
                records = db.query(AuditRecord).filter_by(organization_id=org).order_by(AuditRecord.sequence)
                counts = [row.payload["revoked_count"] for row in records
                          if row.payload["event"] == "emergency_session_revocation"]
                if counts != expected or not verify_audit_chain(db, org):
                    raise RuntimeError("Recovery audit mismatch")
            if db.query(OperatorSession).filter_by(revoked_at=None).count():
                raise RuntimeError("Unrevoked browser session")
        return
    client = json.loads(Path("client.json").read_text())
    context = ssl.create_default_context(cafile="cert.pem")
    with httpx.Client(verify=context, trust_env=False) as discovery:
        metadata = discovery.get(ISSUER + "/.well-known/openid-configuration").raise_for_status().json()
        for field, expected in {
            "issuer": ISSUER, "authorization_endpoint": PROTOCOL + "/auth",
            "token_endpoint": PROTOCOL + "/token", "jwks_uri": PROTOCOL + "/certs",
        }.items():
            if metadata[field] != expected:
                raise RuntimeError("Unexpected Keycloak discovery response")

        def signing_key(url):
            jwks = discovery.get(url).raise_for_status().json()
            key, = [key for key in jwks["keys"] if key.get("use") == "sig" and key.get("alg") == "RS256"]
            return key

        current = signing_key(PROTOCOL + "/certs")
        # The standby's pinned, private TLS endpoint is fixed by the test operator.
        standby = signing_key("https://localhost:18447/realms/rehearsal/protocol/openid-connect/certs")
    if current["kid"] == standby["kid"] or current["n"] == standby["n"]:
        raise RuntimeError("Two independent signing keys are required")
    provider = Provider(ISSUER, "dashboard", client["secret"], PROTOCOL + "/auth",
                        PROTOCOL + "/token", ORIGIN, KeySet.import_key_set({"keys": [current, standby]}))
    rotated = replace(provider, public_keys=KeySet.import_key_set({"keys": [standby]}))
    redis = Redis(host="127.0.0.1", port=16379, socket_timeout=3)
    redis.ping()
    login = LoginFlow(provider, redis, transport=httpx2.HTTPTransport(verify=context))

    def retire_original(*_):
        login.provider = rotated
        Path("retired").touch()

    signal.signal(signal.SIGUSR1, retire_original)
    with SessionLocal.begin() as db:
        db.add_all(Organization(id=name, name=name) for name in ("alpha", "beta"))
    with SessionLocal() as db:
        user = bootstrap_admin(db, organization_id="alpha", issuer=ISSUER, subject=client["subject"])
    with SessionLocal.begin() as db:
        db.add(OrganizationMembership(organization_id="beta", user_id=user, role="REVIEWER"))

    app = FastAPI(openapi_url=None)
    app.include_router(browser_router(login, SessionLocal, limiter=LoginRateLimiter(redis, 15, 60)))

    @app.get("/{path:path}")
    def dashboard(path: str):
        if path != "sign-in" and not path.startswith("_next/static/"):
            raise HTTPException(404)
        asset = httpx.get("http://127.0.0.1:13101/" + path, trust_env=False)
        return Response(asset.content, status_code=asset.status_code, media_type=asset.headers.get("content-type"))

    Path("server.pid").write_text(str(os.getpid()))
    uvicorn.run(app, host="127.0.0.1", port=18444, ssl_certfile="cert.pem",
                ssl_keyfile="key.pem", **server_options("127.0.0.1"))


if __name__ == "__main__":
    main()
