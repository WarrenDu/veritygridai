from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
import pytest
from sqlalchemy import select

from app import identities, sessions
from app.audit import verify_audit_chain
from app.models import AuditRecord, OperatorSession, OrganizationMembership, UserIdentity

ORIGIN = "https://console.example"
START = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def login(identity_store, monkeypatch):
    monkeypatch.setattr(sessions, "utcnow", lambda: START)
    with identity_store() as db:
        uid = identities.bootstrap_admin(db, organization_id="a", issuer=ORIGIN, subject="human")
        with db.begin():
            db.add(OrganizationMembership(user_id=uid, organization_id="b", role="REVIEWER"))
        secret = sessions.issue_after_verification(db, generation=1, issuer=ORIGIN, subject="human",
                                                  organization_id="a", role="ADMIN")
    return uid, secret


def check(store, secret, **overrides):
    args = dict(token=secret.token, organization_id="a", role="ADMIN", method="GET")
    with store() as db, sessions.authorized_session(db, **{**args, **overrides}) as actor:
        return actor


def test_issue_only_known_subject_and_keep_credentials_out_of_storage(identity_store, login):
    uid, secret = login
    with identity_store() as db:
        for issuer, subject in [(ORIGIN, "unknown"), ("https://other.example", "human")]:
            with pytest.raises(HTTPException):
                sessions.issue_after_verification(db, generation=1, issuer=issuer, subject=subject,
                                                  organization_id="a", role="ADMIN")
        row = db.scalars(select(OperatorSession)).one()
        audit = db.scalars(select(AuditRecord.payload)).all()
        for value in [secret.token, secret.csrf]:
            assert value not in str(vars(row)) + str(audit) + repr(secret)
        assert len(db.scalars(select(UserIdentity)).all()) == 1
    assert check(identity_store, secret) == "user:" + uid
    for changes in [{"role": "REVIEWER"}, {"organization_id": "b", "role": "REVIEWER"},
                    {"token": secret.csrf}, {"token": ""}]:
        with pytest.raises(HTTPException):
            check(identity_store, secret, **changes)


def test_must_recheck_current_membership_and_account(identity_store, login):
    uid, secret = login
    with identity_store.begin() as db:
        db.get(OrganizationMembership, ("a", uid)).role = "REVIEWER"
    for role in ("ADMIN", "REVIEWER"):
        with pytest.raises(HTTPException):
            check(identity_store, secret, role=role)
    with identity_store.begin() as db:
        member = db.get(OrganizationMembership, ("a", uid))
        member.role = "ADMIN"
        member.disabled_at = START
    with pytest.raises(HTTPException):
        check(identity_store, secret)
    with identity_store() as db:
        identities.set_account_active(db, user_id=uid, active=False)
        assert db.scalars(select(OperatorSession)).one().revoked_at is not None
    with pytest.raises(HTTPException) as error:
        check(identity_store, secret)
    assert error.value.status_code == 401


def test_mutations_require_proof_and_exact_origin(identity_store, login):
    _, secret = login
    for proof in [None, sessions.MutationProof(secret.token, ORIGIN, ORIGIN),
                  sessions.MutationProof(secret.csrf, ORIGIN + ".invalid", ORIGIN)]:
        with pytest.raises(HTTPException):
            check(identity_store, secret, method="POST", proof=proof)
    proof = sessions.MutationProof(secret.csrf, ORIGIN, ORIGIN)
    assert check(identity_store, secret, method="POST", proof=proof)


def test_atomic_switch_replay_logout_and_audit(identity_store, login):
    uid, old = login
    proof = sessions.MutationProof(old.csrf, ORIGIN, ORIGIN)
    with identity_store() as db:
        with pytest.raises(HTTPException):
            sessions.revoke_or_switch(db, token=old.token, proof=proof, target=("b", "ADMIN"))
        assert check(identity_store, old)
        new = sessions.revoke_or_switch(db, token=old.token, proof=proof, target=("b", "REVIEWER"))
        assert new.token != old.token and new.csrf != old.csrf
        with pytest.raises(HTTPException):
            check(identity_store, old)
        assert check(identity_store, new, organization_id="b", role="REVIEWER") == "user:" + uid
        with pytest.raises(HTTPException):
            sessions.revoke_or_switch(db, token=new.token, proof=proof)
        sessions.revoke_or_switch(db, token=new.token, proof=sessions.MutationProof(new.csrf, ORIGIN, ORIGIN))
        with pytest.raises(HTTPException):
            check(identity_store, new, organization_id="b", role="REVIEWER")
        assert all(verify_audit_chain(db, org) for org in ["a", "b"])


@pytest.mark.parametrize("keep_alive", [False, True])
def test_exact_idle_and_absolute_boundaries(identity_store, login, monkeypatch, keep_alive):
    _, secret = login
    if keep_alive:
        for minutes in range(20, 480, 20):
            monkeypatch.setattr(sessions, "utcnow", lambda: START + timedelta(minutes=minutes))
            check(identity_store, secret)
    end = START + (sessions.ABSOLUTE if keep_alive else sessions.IDLE)
    monkeypatch.setattr(sessions, "utcnow", lambda: end)
    with pytest.raises(HTTPException):
        check(identity_store, secret)


def test_switch_keeps_original_absolute_deadline(identity_store, login, monkeypatch):
    _, old = login
    monkeypatch.setattr(sessions, "utcnow", lambda: START + timedelta(minutes=10))
    with identity_store() as db:
        new = sessions.revoke_or_switch(db, token=old.token, target=("b", "REVIEWER"),
                                        proof=sessions.MutationProof(old.csrf, ORIGIN, ORIGIN))
        assert check(identity_store, new, organization_id="b", role="REVIEWER")
        deadlines = db.scalars(select(OperatorSession.expires_at)).all()
        assert len(deadlines) == 2 and deadlines[0] == deadlines[1]


def test_disable_revokes_all_organizations(identity_store, login):
    uid, first = login
    with identity_store() as db:
        second = sessions.issue_after_verification(db, generation=0, issuer=ORIGIN, subject="human",
                                                   organization_id="b", role="REVIEWER")
        identities.set_account_active(db, user_id=uid, active=False)
        rows = db.scalars(select(OperatorSession)).all()
        assert len(rows) == 2 and all(row.revoked_at is not None for row in rows)
    for secret, org, role in [(first, "a", "ADMIN"), (second, "b", "REVIEWER")]:
        with pytest.raises(HTTPException) as exc:
            check(identity_store, secret, organization_id=org, role=role)
        assert exc.value.status_code == 401


def test_recovery_preview_confirmation_and_scope(identity_store, login, monkeypatch, capsys):
    from app import session_recovery as recovery
    from app.models import SessionGeneration

    _, first = login
    monkeypatch.setattr(recovery, "SessionLocal", identity_store)
    monkeypatch.delenv("VERITYGRID_DATABASE_URL", raising=False)
    with pytest.raises(SystemExit):
        recovery.main(["--all-organizations", "--confirm-revoke", "all-organizations"])
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    with pytest.raises(SystemExit):
        recovery.main(["--organization", "missing", "--confirm-revoke", "org/missing"])
    with identity_store() as db:
        second = sessions.issue_after_verification(db, generation=0, issuer=ORIGIN, subject="human",
                                                   organization_id="b", role="REVIEWER")
    recovery.main(["--organization", "a"])
    assert "Preview only" in capsys.readouterr().out
    for args in [[], ["--organization", "a", "--confirm-revoke", "org/b"],
                 ["--all-organizations", "--confirm-revoke", "org/a"]]:
        with pytest.raises(SystemExit):
            recovery.main(args)
    assert check(identity_store, first)
    with identity_store() as db:
        assert db.get(SessionGeneration, "a").generation == 1
        assert db.get(SessionGeneration, "b") is None
    recovery.main(["--organization", "a", "--confirm-revoke", "org/a"])
    with pytest.raises(HTTPException) as denied:
        check(identity_store, first)
    assert denied.value.status_code == 401
    assert check(identity_store, second, organization_id="b", role="REVIEWER")
    recovery.main(["--all-organizations", "--confirm-revoke", "all-organizations"])
    with pytest.raises(HTTPException):
        check(identity_store, second, organization_id="b", role="REVIEWER")
    with identity_store() as db:
        assert sessions.login_generation(db, "a") == 3
        assert sessions.login_generation(db, "b") == 1
        assert all(verify_audit_chain(db, org) for org in ("a", "b"))
        events = [p for p in db.scalars(select(AuditRecord.payload).order_by(AuditRecord.sequence))
                  if p["event"] == "emergency_session_revocation"]
        assert sorted(p["revoked_count"] for p in events) == [0, 1, 1]
        output = str(events) + capsys.readouterr().out
        for token in (first.token, first.csrf, second.token, second.csrf):
            assert token not in output


def test_verify_recovery_matches_run_and_scope_without_writes(identity_store, login, monkeypatch, capsys):
    from app import session_recovery as recovery

    monkeypatch.setattr(recovery, "SessionLocal", identity_store)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    one = ["--organization", "a"]
    all_orgs = ["--all-organizations"]
    recovery.main(one + ["--confirm-revoke", "org/a"])
    receipt = capsys.readouterr().out.split("Recovery ID = ")[1].strip()
    verify = ["--verify-recovery", receipt]
    recovery.main(one + verify)
    assert "Organizations checked = 1" in capsys.readouterr().out
    for args in [all_orgs + verify, ["--organization", "b"] + verify, one + ["--verify-recovery", "invalid"],
                 one + verify + ["--confirm-revoke", "org/a"]]:
        with pytest.raises(SystemExit):
            recovery.main(args)
    with identity_store() as db:
        assert sessions.login_generation(db, "a") == 2
        assert sessions.login_generation(db, "b") == 0
        assert len(db.scalars(select(AuditRecord).where(AuditRecord.organization_id == "a")).all()) == 3
    recovery.main(all_orgs + ["--confirm-revoke", "all-organizations"])
    latest = capsys.readouterr().out.split("Recovery ID = ")[1].strip()
    assert latest != receipt
    with pytest.raises(SystemExit, match="verification failed"):
        recovery.main(one + verify)
    with pytest.raises(SystemExit, match="verification failed"):
        recovery.main(one + ["--verify-recovery", latest])
    recovery.main(all_orgs + ["--verify-recovery", latest])
    assert "Organizations checked = 2" in capsys.readouterr().out


@pytest.mark.parametrize("change", ["new_session", "audit_damage", "counter_reset", "removed_org"])
def test_verify_recovery_rejects_changed_state(identity_store, login, change):
    from app.models import Organization, SessionGeneration
    from app.session_recovery import recover, verify_recovery

    with identity_store() as db:
        _, _, receipt = recover(db, organization_id=None, apply=True)
    if change == "new_session":
        with identity_store() as db:
            fresh = sessions.issue_after_verification(db, generation=1, issuer=ORIGIN, subject="human",
                                                       organization_id="b", role="REVIEWER")
    elif change == "removed_org":
        with identity_store.begin() as db:
            db.add(Organization(id="c", name="c"))
        with identity_store() as db:
            _, _, receipt = recover(db, organization_id=None, apply=True)
        with identity_store.begin() as db:
            db.delete(db.get(SessionGeneration, "c"))
            db.delete(db.scalar(select(AuditRecord).where(AuditRecord.organization_id == "c")))
            db.flush()
            db.delete(db.get(Organization, "c"))
    else:
        with identity_store.begin() as db:
            if change == "audit_damage":
                db.scalar(select(AuditRecord).where(AuditRecord.organization_id == "b")).record_hash = "0" * 64
            else:
                db.delete(db.get(SessionGeneration, "b"))
    with identity_store() as db, pytest.raises(ValueError):
        verify_recovery(db, organization_id=None, recovery_id=receipt)
    if change == "new_session":
        assert check(identity_store, fresh, organization_id="b", role="REVIEWER")


def test_recovery_rolls_back_every_tenant_on_audit_failure(identity_store, login, monkeypatch):
    from app import session_recovery as recovery

    original = recovery.append_audit

    def fail_second(db, org, *args, **kwargs):
        if org == "b":
            raise RuntimeError("audit unavailable")
        return original(db, org, *args, **kwargs)

    monkeypatch.setattr(recovery, "append_audit", fail_second)
    with identity_store() as db, pytest.raises(RuntimeError):
        recovery.recover(db, organization_id=None, apply=True)
    assert check(identity_store, login[1])
    with identity_store() as db:
        assert sessions.login_generation(db, "a") == 1
        assert sessions.login_generation(db, "b") == 0
        assert verify_audit_chain(db, "a")
