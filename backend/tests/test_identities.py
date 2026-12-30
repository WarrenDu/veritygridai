from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi import HTTPException
import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import identities, sessions
from app.audit import verify_audit_chain
from app.db import write_transaction
from app.main import app, initialize_sqlite_schema
from app.models import AuditRecord, Organization, OrganizationMembership, UserIdentity, utcnow
from app.operators import require_membership


ISSUER = "https://issuer.example"


def test_migrate_existing_org_and_round_trip(gateway_database):
    engine = gateway_database
    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        if engine.dialect.name == "postgresql":
            command.downgrade(config, "0007")
        else:
            command.upgrade(config, "0007")
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
        conn.execute(Organization.__table__.insert().values(id="old", name="Existing"))
        command.upgrade(config, "head")
        command.check(config)
        assert conn.scalar(select(UserIdentity.id)) is None
        assert inspect(conn).has_table("session_generations")
        if engine.dialect.name == "sqlite":
            assert conn.scalar(text("PRAGMA user_version")) == 11
        assert inspect(conn).has_table("pending_reviewers")
        command.downgrade(config, "0010")
        assert not inspect(conn).has_table("pending_reviewers")
        if engine.dialect.name == "sqlite":
            assert conn.scalar(text("PRAGMA user_version")) == 9
        command.downgrade(config, "0009")
        assert not inspect(conn).has_table("session_generations")
        if engine.dialect.name == "sqlite":
            assert conn.scalar(text("PRAGMA user_version")) == 8
        command.downgrade(config, "0007")
        assert not inspect(conn).has_table("organization_memberships")
        assert not inspect(conn).has_table("user_identities")
        assert conn.scalar(select(Organization.name)) == "Existing"
        command.upgrade(config, "head")
        command.check(config)


def test_approval_upgrade_keeps_historical_context_unknown(gateway_database):
    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    with gateway_database.begin() as conn:
        config.attributes["connection"] = conn
        if conn.dialect.name == "postgresql":
            command.downgrade(config, "0011")
        else:
            command.upgrade(config, "0011")
        conn.execute(text(
            "INSERT INTO approval_requests (id, organization_id, agent_id, session_id, tool_name, "
            "action_parameters, action_fingerprint, policy_version, status, expires_at, created_at) "
            "VALUES ('old', 'org', 'agent', 'session', 'issue_refund', '{}', 'digest', 'v1', "
            "'PENDING', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ))
        if conn.dialect.name == "sqlite":
            with Session(conn) as db:
                initialize_sqlite_schema(db)
                initialize_sqlite_schema(db)
                db.commit()
            assert conn.scalar(text("PRAGMA user_version")) == 11
        command.upgrade(config, "head")
        command.check(config)
        assert conn.execute(text(
            "SELECT tool_version, side_effect, approval_reason FROM approval_requests WHERE id='old'"
        )).one() == (None, None, None)


@pytest.mark.parametrize("version", [6, 8, 9])
def test_legacy_sqlite_creates_identity_tables_once(gateway_database, version):
    if gateway_database.dialect.name != "sqlite":
        pytest.skip("SQLite startup only")
    with Session(gateway_database) as db, write_transaction(db):
        Organization.__table__.create(db.connection())
        db.execute(text(f"PRAGMA user_version = {version}"))
        initialize_sqlite_schema(db)
        db.add(UserIdentity(issuer=ISSUER, subject="pending"))
        db.flush()
        initialize_sqlite_schema(db)
        assert db.scalar(text("PRAGMA user_version")) == 11
        assert db.scalar(select(UserIdentity.subject)) == "pending"
        assert inspect(db.connection()).has_table("organization_memberships")
        assert inspect(db.connection()).has_table("session_generations")
        assert inspect(db.connection()).has_table("pending_reviewers")


def test_membership_integrity(identity_store):
    with identity_store.begin() as db:
        user = UserIdentity(issuer=ISSUER, subject="one")
        db.add(user)
        db.flush()
        db.add(OrganizationMembership(user_id=user.id, organization_id="a", role="REVIEWER"))
    for invalid in [
        UserIdentity(issuer=ISSUER, subject="one"),
        UserIdentity(issuer=ISSUER, subject=" "),
        OrganizationMembership(user_id=user.id, organization_id="a", role="ADMIN"),
        OrganizationMembership(user_id=user.id, organization_id="b", role="OWNER"),
        OrganizationMembership(user_id=user.id, organization_id="missing", role="ADMIN"),
        OrganizationMembership(user_id="missing", organization_id="b", role="REVIEWER"),
    ]:
        with pytest.raises(IntegrityError), identity_store.begin() as db:
            db.add(invalid)
    with identity_store.begin() as db:
        db.add(UserIdentity(issuer="https://other.example", subject="one"))


def test_exact_roles_tenant_isolation_activation_and_revocation(identity_store):
    with identity_store.begin() as db:
        user = UserIdentity(issuer=ISSUER, subject="one")
        db.add(user)
        db.flush()
        for org, role in [("a", "ADMIN"), ("b", "REVIEWER")]:
            db.add(OrganizationMembership(user_id=user.id, organization_id=org, role=role))

    def access(org, role):
        with identity_store() as db:
            return require_membership(db, user_id=user.id, organization_id=org, role=role)

    def denied(org, role):
        with pytest.raises(HTTPException) as exc:
            access(org, role)
        assert exc.value.status_code == 403

    denied("a", "ADMIN")
    with identity_store() as db:
        identities.set_account_active(db, user_id=user.id, active=True)
        identities.set_account_active(db, user_id=user.id, active=True)
        assert [sessions.login_generation(db, org) for org in ("a", "b")] == [1, 1]
    assert access("a", "ADMIN") == access("b", "REVIEWER") == "user:" + user.id
    denied("a", "REVIEWER")
    denied("b", "ADMIN")
    denied("other", "ADMIN")
    denied("a", "OWNER")
    with identity_store.begin() as db:
        db.get(OrganizationMembership, ("a", user.id)).disabled_at = utcnow()
    denied("a", "ADMIN")
    assert access("b", "REVIEWER")
    with identity_store() as db:
        identities.set_account_active(db, user_id=user.id, active=False)
        with pytest.raises(ValueError):
            identities.set_account_active(db, user_id=user.id, active=True)
    denied("b", "REVIEWER")
    with identity_store() as db:
        for org in ("a", "b"):
            assert verify_audit_chain(db, org)
            events = db.scalars(select(AuditRecord).where(AuditRecord.organization_id == org)
                                .order_by(AuditRecord.sequence)).all()
            assert [r.payload["event"] for r in events] == ["user_activated", "user_disabled"]


def test_offline_bootstrap_cannot_promote_or_reuse_an_identity(identity_store, monkeypatch):
    monkeypatch.setattr(identities, "SessionLocal", identity_store)
    args = ["--organization", "a", "--issuer", ISSUER, "--subject", "provider-subject", "--confirm-organization"]
    with pytest.raises(SystemExit):
        identities.main(args + ["b"])
    identities.main(args + ["a"])
    with identity_store() as db:
        user_id = db.scalar(select(UserIdentity.id))
        assert require_membership(db, user_id=user_id, organization_id="a", role="ADMIN")
        record = db.scalars(select(AuditRecord)).one()
        assert "provider-subject" not in str(record.payload)
        assert verify_audit_chain(db, "a")
    with identity_store() as db:
        identities.set_account_active(db, user_id=user_id, active=False)
    for org, subject in [("a", "replacement"), ("b", "provider-subject"), ("unknown", "new")]:
        with pytest.raises(ValueError), identity_store() as db:
            identities.bootstrap_admin(db, organization_id=org, issuer=ISSUER, subject=subject)
    assert not any(path.startswith(("/api/v1/auth", "/api/v1/users")) for path in app.openapi()["paths"])


def test_bootstrap_rolls_back_on_audit_failure(identity_store, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("audit failed")

    monkeypatch.setattr(identities, "append_audit", fail)
    with pytest.raises(RuntimeError), identity_store() as db:
        identities.bootstrap_admin(db, organization_id="a", issuer=ISSUER, subject="one")
    with identity_store() as db:
        assert db.scalar(select(UserIdentity.id)) is None
        assert db.scalar(select(OrganizationMembership.user_id)) is None
        assert sessions.login_generation(db, "a") == 0


def test_concurrent_bootstrap_has_one_winner(identity_store):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    ready = Barrier(2)

    def provision(subject):
        with identity_store() as db:
            ready.wait(timeout=10)
            try:
                return identities.bootstrap_admin(db, organization_id="a", issuer=ISSUER, subject=subject)
            except ValueError as error:
                assert "already exists" in str(error)
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [result for result in pool.map(provision, ["first", "second"]) if result]
    assert len(winners) == 1
    with identity_store() as db:
        assert db.scalars(select(UserIdentity.id)).all() == winners
        assert db.scalars(select(OrganizationMembership.user_id)).all() == winners
        assert db.scalars(select(AuditRecord)).one().payload["user_id"] == winners[0]


def test_bootstrap_never_upgrades_reviewer(identity_store):
    with identity_store.begin() as db:
        user = UserIdentity(issuer=ISSUER, subject="reviewer", activated_at=utcnow())
        db.add(user)
        db.flush()
        db.add(OrganizationMembership(organization_id="a", user_id=user.id, role="REVIEWER"))
    with pytest.raises(ValueError), identity_store() as db:
        identities.bootstrap_admin(db, organization_id="a", issuer=ISSUER, subject="reviewer")
    with identity_store() as db:
        assert db.get(OrganizationMembership, ("a", user.id)).role == "REVIEWER"
