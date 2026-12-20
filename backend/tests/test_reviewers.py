from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi import HTTPException
import pytest
from sqlalchemy import select

from app import identities, reviewers, sessions
from app.audit import verify_audit_chain
from app.models import AuditRecord, OrganizationMembership, PendingReviewer, UserIdentity, utcnow

ISSUER = "https://identity.example"
ORIGIN = "https://console.example"
SUBJECT = "verified-subject"


def login(store, org, subject, role, generation=0):
    with store() as db:
        secret = sessions.issue_after_verification(db, generation=generation, issuer=ISSUER, subject=subject,
                                                   organization_id=org, role=role)
    return dict(organization_id=org, token=secret.token, proof=sessions.MutationProof(secret.csrf, ORIGIN, ORIGIN))


@pytest.fixture
def admins(identity_store):
    for org in ("a", "b"):
        with identity_store() as db:
            identities.bootstrap_admin(db, organization_id=org, issuer=ISSUER, subject=org)
    return [login(identity_store, org, org, "ADMIN") for org in ("a", "b")]


@pytest.fixture
def staged(identity_store, admins):
    with identity_store() as db:
        return reviewers.stage(db, organization_id="a", issuer=ISSUER, subject=SUBJECT)


def test_staging_and_approval_require_fresh_login(identity_store, admins, staged):
    admin, other = admins
    with pytest.raises(HTTPException):
        login(identity_store, "a", SUBJECT, "REVIEWER")
    for org, subject in [("a", SUBJECT), ("b", SUBJECT), ("a", "b"), ("absent", "new")]:
        with identity_store() as db, pytest.raises(ValueError):
            reviewers.stage(db, organization_id=org, issuer=ISSUER, subject=subject)
    for invalid in [other, {**other, "organization_id": "a"}, {**admin, "proof": None},
                    {**admin, "proof": sessions.MutationProof(admin["proof"].csrf, ISSUER, ORIGIN)}]:
        with identity_store() as db, pytest.raises(HTTPException):
            reviewers.decide(db, **invalid, request_id=staged, approve=True)
    with identity_store() as db:
        uid = reviewers.decide(db, **admin, request_id=staged, approve=True)
        assert db.get(PendingReviewer, staged) is None
        assert db.get(OrganizationMembership, ("a", uid)).role == "REVIEWER"
        assert sessions.login_generation(db, "b") == 0
        events = db.scalars(select(AuditRecord.payload).where(
            AuditRecord.organization_id == "a").order_by(AuditRecord.sequence)).all()
        actor_id = db.scalar(select(UserIdentity.id).where(UserIdentity.subject == "a"))
        assert events[-1] == dict(event="reviewer_approved", request_id=staged, user_id=uid,
                                  operator_id="user:" + actor_id)
        assert SUBJECT not in str(events) and admin["token"] not in str(events)
        assert verify_audit_chain(db, "a")
    with identity_store() as db, pytest.raises(HTTPException):
        reviewers.decide(db, **admin, request_id=staged, approve=True)
    for org, role, generation in [("a", "REVIEWER", 0), ("a", "ADMIN", 1), ("b", "REVIEWER", 0)]:
        with pytest.raises(HTTPException):
            login(identity_store, org, SUBJECT, role, generation)
    reviewer = login(identity_store, "a", SUBJECT, "REVIEWER", 1)
    with identity_store() as db:
        second = reviewers.stage(db, organization_id="a", issuer=ISSUER, subject="another")
        with pytest.raises(HTTPException):
            reviewers.decide(db, **reviewer, request_id=second, approve=True)
        assert reviewers.decide(db, **admin, request_id=second, approve=False) is None
        assert db.scalar(select(UserIdentity.id).where(UserIdentity.subject == "another")) is None


def test_disable_revokes_only_target_membership(identity_store, admins, staged):
    admin, other = admins
    with identity_store() as db:
        uid = reviewers.decide(db, **admin, request_id=staged, approve=True)
    with identity_store.begin() as db:
        db.add(OrganizationMembership(organization_id="b", user_id=uid, role="REVIEWER"))
        owner = db.scalar(select(UserIdentity.id).where(UserIdentity.subject == "a"))
    first = login(identity_store, "a", SUBJECT, "REVIEWER", 1)
    second = login(identity_store, "b", SUBJECT, "REVIEWER")
    for actor, target in [(admin, owner), (first, uid), ({**other, "organization_id": "a"}, uid)]:
        with identity_store() as db, pytest.raises(HTTPException):
            reviewers.disable(db, **actor, user_id=target)
    with identity_store() as db:
        reviewers.disable(db, **admin, user_id=uid)
        with pytest.raises(HTTPException) as denied, sessions.session_scope(db, first["token"]):
            pytest.fail("Disabled reviewer retained access")
        assert denied.value.status_code == 401
        with sessions.session_scope(db, second["token"]) as scope:
            assert scope[:2] == ("b", "REVIEWER")
        assert verify_audit_chain(db, "a")
    with pytest.raises(HTTPException):
        login(identity_store, "a", SUBJECT, "REVIEWER", 1)


def test_audit_failure_preserves_pending_request(identity_store, admins, staged, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(reviewers, "append_audit", fail)
    with identity_store() as db, pytest.raises(RuntimeError):
        reviewers.decide(db, **admins[0], request_id=staged, approve=True)
    with identity_store() as db:
        assert db.get(PendingReviewer, staged) is not None
        assert db.scalar(select(UserIdentity.id).where(UserIdentity.subject == SUBJECT)) is None
        assert sessions.login_generation(db, "a") == 0


def test_concurrent_decisions_have_one_winner(identity_store, admins, staged):
    ready = Barrier(2)

    def approve():
        with identity_store() as db:
            ready.wait(timeout=10)
            try:
                return reviewers.decide(db, **admins[0], request_id=staged, approve=True)
            except HTTPException as exc:
                assert exc.status_code == 404
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: approve(), range(2)))
    assert sum(bool(result) for result in results) == 1
    with identity_store() as db:
        assert verify_audit_chain(db, "a")
        assert sessions.login_generation(db, "a") == 1


def test_host_confirmation_and_no_implicit_admin(identity_store, monkeypatch, capsys):
    monkeypatch.setattr(reviewers, "SessionLocal", identity_store)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    monkeypatch.setattr(reviewers, "getpass", lambda _: SUBJECT)
    args = ["--issuer", ISSUER, "--organization", "a", "--confirm-organization"]
    with pytest.raises(SystemExit):
        reviewers.main(args + ["b"])
    with pytest.raises(SystemExit):
        reviewers.main(args + ["a"])
    with identity_store() as db:
        identities.bootstrap_admin(db, organization_id="a", issuer=ISSUER, subject="owner")
    reviewers.main(args + ["a"])
    assert SUBJECT not in capsys.readouterr().out
    with identity_store() as db, pytest.raises(ValueError):
        identities.bootstrap_admin(db, organization_id="b", issuer=ISSUER, subject=SUBJECT)


def test_disabled_admin_cannot_approve_or_receive_new_requests(identity_store, admins, staged):
    with identity_store.begin() as db:
        admin = db.scalar(select(OrganizationMembership).where(OrganizationMembership.organization_id == "a"))
        admin.disabled_at = utcnow()
    with identity_store() as db, pytest.raises(HTTPException):
        reviewers.decide(db, **admins[0], request_id=staged, approve=True)
    with identity_store() as db, pytest.raises(ValueError):
        reviewers.stage(db, organization_id="a", issuer=ISSUER, subject="new")
    with identity_store() as db:
        assert db.get(PendingReviewer, staged) is not None


def test_disable_audit_failure_keeps_reviewer_session_valid(identity_store, admins, staged, monkeypatch):
    with identity_store() as db:
        uid = reviewers.decide(db, **admins[0], request_id=staged, approve=True)
    reviewer = login(identity_store, "a", SUBJECT, "REVIEWER", 1)

    def fail(*args, **kwargs):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(reviewers, "append_audit", fail)
    with identity_store() as db, pytest.raises(RuntimeError):
        reviewers.disable(db, **admins[0], user_id=uid)
    with identity_store() as db, sessions.session_scope(db, reviewer["token"]) as scope:
        assert scope[:2] == ("a", "REVIEWER")
