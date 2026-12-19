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
        secret = sessions.issue_after_verification(db, issuer=ORIGIN, subject="human",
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
                sessions.issue_after_verification(db, issuer=issuer, subject=subject,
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
        second = sessions.issue_after_verification(db, issuer=ORIGIN, subject="human",
                                                   organization_id="b", role="REVIEWER")
        identities.set_account_active(db, user_id=uid, active=False)
        rows = db.scalars(select(OperatorSession)).all()
        assert len(rows) == 2 and all(row.revoked_at is not None for row in rows)
    for secret, org, role in [(first, "a", "ADMIN"), (second, "b", "REVIEWER")]:
        with pytest.raises(HTTPException) as exc:
            check(identity_store, secret, organization_id=org, role=role)
        assert exc.value.status_code == 401
