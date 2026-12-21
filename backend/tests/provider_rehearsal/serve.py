"""Loopback-only demo application. Run in a new directory with a disposable database."""
from datetime import timedelta
import json
import os
from pathlib import Path
import signal
import ssl
import subprocess
import sys

import httpx
import httpx2
from fastapi import HTTPException, Response
from redis import Redis
from sqlalchemy import text
import uvicorn

from app.audit import verify_audit_chain
from app.db import SessionLocal
from app.identities import bootstrap_admin
from app.models import AuditRecord, OperatorSession, Organization, OrganizationMembership, PendingReviewer, utcnow
from app.oidc import LoginFlow
from app.oidc_preflight import check_provider, load_settings
from app.oidc_browser import browser_preview
from app.rate_limit import LoginRateLimiter
from app.reviewers import CLEANUP_LIMIT, REVIEW_WINDOW, cleanup_status, expire, onboarding_preflight, request_outcome, stage
from app.server import server_options


def cleanup_reviewers(issuer, subject):
    # The browser has already attempted to approve the expired candidate.
    with SessionLocal() as db:
        candidate = db.query(PendingReviewer).filter_by(organization_id="alpha", subject=subject).one()
        if candidate.issuer != issuer or cleanup_status(db, organization_id="alpha")["expired_count"] != 1:
            raise RuntimeError("Unexpected expired candidate")
        original_id = candidate.id
    for i in range(CLEANUP_LIMIT):
        with SessionLocal() as db:
            stage(db, organization_id="alpha", issuer=issuer, subject=f"cleanup-fixture-{i}")
    with SessionLocal.begin() as db:
        db.query(PendingReviewer).filter_by(organization_id="alpha").filter(PendingReviewer.id != original_id).update({
            PendingReviewer.created_at: utcnow() - REVIEW_WINDOW,
        })
    for count in (CLEANUP_LIMIT + 1, 1, 0):
        status = subprocess.run([
            sys.executable, "-m", "app.reviewers", "--organization", "alpha",
            "--confirm-organization", "alpha", "--cleanup-status",
        ], capture_output=True, timeout=15)
        if status.returncode != (3 if count else 0) or json.loads(status.stdout)["expired_count"] != count:
            raise RuntimeError("Unexpected reviewer cleanup status")
        if count:
            for apply in (False, True):
                with SessionLocal() as db:
                    if expire(db, organization_id="alpha", apply=apply) != min(count, CLEANUP_LIMIT):
                        raise RuntimeError("Unexpected reviewer cleanup batch")
    with SessionLocal() as db:
        stage(db, organization_id="alpha", issuer=issuer, subject=subject)
        report = onboarding_preflight(db, organization_id="alpha", issuer=issuer)
        if (report["host_actor"] != f"host:uid:{os.geteuid()}" or not report["active_admin_for_issuer"]
                or report["expired_count"] or report["future_count"] or report["eligible_other_issuer_count"]):
            raise RuntimeError("Reviewer preflight failed after cleanup")
    print("Reviewer backlog monitored, previewed and cleared in two batches")


def main():
    url = os.environ.get("VERITYGRID_DATABASE_URL")
    postgres = url == "postgresql+psycopg://veritygrid@127.0.0.1:15432/veritygrid"
    if postgres:
        if os.environ.get("PGPASSFILE") != str(Path.cwd() / "pgpass"):
            raise RuntimeError("Expected the private rehearsal password file")
        with SessionLocal() as db:
            role = db.execute(text(
                "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = current_user"
            )).one()
            if tuple(role) != ("veritygrid", False, False, False):
                raise RuntimeError("Expected the restricted application role")
    elif url != "sqlite:///rehearsal.db":
        raise RuntimeError("A disposable rehearsal database is required")
    if sys.argv[1:] == ["--grant-id"]:
        with SessionLocal() as db:
            events = db.query(AuditRecord).filter_by(organization_id="alpha")
            grant, = [r.payload for r in events if r.payload["event"] == "reviewer_approved"]
            print(grant["user_id"])
        return
    if sys.argv[1:] == ["--age-request"]:
        with SessionLocal.begin() as db:
            request = db.query(PendingReviewer).filter_by(organization_id="alpha").one()
            request.created_at = utcnow() - REVIEW_WINDOW
        return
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
            grant = db.query(OrganizationMembership).filter_by(organization_id="alpha", role="REVIEWER").one()
            events = db.query(AuditRecord).filter_by(organization_id="alpha")
            host_events = [r.payload for r in events if r.payload["event"] in ("reviewer_staged", "reviewer_expired")]
            staged = {e["request_id"] for e in host_events if e["event"] == "reviewer_staged"}
            expired = {e["request_id"] for e in host_events if e["event"] == "reviewer_expired"}
            approval, = [r.payload for r in events if r.payload["event"] == "reviewer_approved"]
            admin = db.query(OrganizationMembership).filter_by(organization_id="alpha", role="ADMIN").one()
            if (len(expired) != CLEANUP_LIMIT + 1 or len(host_events) != 2 * len(expired) + 1 or not expired < staged
                    or staged - expired != {approval["request_id"]}
                    or any(e["operator_id"] != f"host:uid:{os.geteuid()}" for e in host_events)
                    or approval["operator_id"] != "user:" + admin.user_id):
                raise RuntimeError("Reviewer lifecycle audit mismatch")
            if approval["user_id"] != grant.user_id:
                raise RuntimeError("Reviewer grant audit mismatch")
            subject = json.loads(Path("client.json").read_text())["reviewer"]
            markers = [subject, grant.user_id]
            if postgres:
                markers.append(Path("pgpass").read_text().strip().rsplit(":", 1)[1])
            for path in ("access1.log", "server1.log", "access2.log", "server2.log"):
                logs = Path(path).read_text()
                if any(marker in logs for marker in markers):
                    raise RuntimeError("Sensitive rehearsal value in logs")
            disabled, = [r.payload for r in events if r.payload["event"] == "reviewer_disabled"]
            if grant.disabled_at is None or disabled["user_id"] != grant.user_id or disabled["revoked_count"] != 1:
                raise RuntimeError("Reviewer disablement audit mismatch")
            report = request_outcome(db, organization_id="alpha", request_id=approval["request_id"], include_actors=True)
            if [(row["event"], row["operator_id"]) for row in report["actors"]] != [
                ("reviewer_staged", f"host:uid:{os.geteuid()}"),
                ("reviewer_approved", "user:" + admin.user_id),
                ("reviewer_disabled", "user:" + admin.user_id),
            ]:
                raise RuntimeError("Reviewer actor report mismatch")
            if db.query(OperatorSession).filter_by(revoked_at=None).count():
                raise RuntimeError("Unrevoked browser session")
        return
    client = json.loads(Path("client.json").read_text())
    context = ssl.create_default_context(cafile="cert.pem")
    settings = load_settings(Path("overlap.json"))
    if sys.argv[1:] == ["--cleanup-reviewers"]:
        cleanup_reviewers(settings.issuer, client["reviewer"])
        return
    if sys.argv[1:] == ["--seed"]:
        with SessionLocal.begin() as db:
            db.add_all(Organization(id=name, name=name) for name in ("alpha", "beta"))
        with SessionLocal() as db:
            user = bootstrap_admin(db, organization_id="alpha", issuer=settings.issuer, subject=client["subject"])
            stage(db, organization_id="alpha", issuer=settings.issuer, subject=client["reviewer"])
        with SessionLocal.begin() as db:
            db.add(OrganizationMembership(organization_id="beta", user_id=user, role="REVIEWER"))
        return
    replica, = sys.argv[1:]
    port = {"1": 18445, "2": 18448}[replica]
    check_provider(settings, context=context)
    provider = settings.provider(client["secret"])
    rotated = load_settings(Path("retired.json")).provider(client["secret"])
    redis = Redis(host="127.0.0.1", port=16379, socket_timeout=3)
    redis.ping()
    login = LoginFlow(provider, redis, transport=httpx2.HTTPTransport(verify=context))

    def retire_original(*_):
        login.provider = rotated
        Path(f"retired{replica}.ready").touch()

    signal.signal(signal.SIGUSR1, retire_original)

    limiter = LoginRateLimiter(redis, settings.requests_per_window, settings.window_seconds)
    app = browser_preview(login, SessionLocal, limiter=limiter)

    @app.get("/{path:path}")
    def dashboard(path: str):
        if path != "sign-in" and not path.startswith("_next/static/"):
            raise HTTPException(404)
        asset = httpx.get("http://127.0.0.1:13101/" + path, trust_env=False)
        return Response(asset.content, status_code=asset.status_code, media_type=asset.headers.get("content-type"))

    Path(f"server{replica}.pid").write_text(str(os.getpid()))
    uvicorn.run(app, host="127.0.0.1", port=port, ssl_certfile="cert.pem",
                ssl_keyfile="key.pem", **server_options(",".join(settings.trusted_proxy_ips)))


if __name__ == "__main__":
    main()
