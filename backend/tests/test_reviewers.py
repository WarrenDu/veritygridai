from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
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
            reviewers.decide(db, **invalid, request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
    with identity_store() as db:
        uid = reviewers.decide(db, **admin, request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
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
        reviewers.decide(db, **admin, request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
    for org, role, generation in [("a", "REVIEWER", 0), ("a", "ADMIN", 1), ("b", "REVIEWER", 0)]:
        with pytest.raises(HTTPException):
            login(identity_store, org, SUBJECT, role, generation)
    reviewer = login(identity_store, "a", SUBJECT, "REVIEWER", 1)
    with identity_store() as db:
        second = reviewers.stage(db, organization_id="a", issuer=ISSUER, subject="another")
        with pytest.raises(HTTPException):
            reviewers.decide(db, **reviewer, request_id=second, approve=True, verified_identity=(ISSUER, "another"))
        assert reviewers.decide(db, **admin, request_id=second, approve=False) is None
        assert db.scalar(select(UserIdentity.id).where(UserIdentity.subject == "another")) is None


def test_disable_revokes_only_target_membership(identity_store, admins, staged):
    admin, other = admins
    with identity_store() as db:
        uid = reviewers.decide(db, **admin, request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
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
        reviewers.decide(db, **admins[0], request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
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
                return reviewers.decide(db, **admins[0], request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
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


def test_staging_requires_admin_for_exact_issuer_in_target_org(identity_store):
    other = ISSUER + "/other"
    for org, issuer in [("a", ISSUER), ("b", other)]:
        with identity_store() as db:
            identities.bootstrap_admin(db, organization_id=org, issuer=issuer, subject=org)
    with identity_store() as db:
        assert not reviewers.onboarding_preflight(db, organization_id="a", issuer=other)["active_admin_for_issuer"]
        before = set(db.scalars(select(AuditRecord.id)))
    with identity_store() as db, pytest.raises(ValueError, match="Cannot stage"):
        reviewers.stage(db, organization_id="a", issuer=other, subject=SUBJECT)
    with identity_store() as db:
        assert db.scalar(select(PendingReviewer)) is None
        assert set(db.scalars(select(AuditRecord.id))) == before
    with identity_store() as db:
        assert reviewers.stage(db, organization_id="b", issuer=other, subject=SUBJECT)


def test_disabled_admin_cannot_approve_or_receive_new_requests(identity_store, admins, staged):
    with identity_store.begin() as db:
        admin = db.scalar(select(OrganizationMembership).where(OrganizationMembership.organization_id == "a"))
        admin.disabled_at = utcnow()
    with identity_store() as db, pytest.raises(HTTPException):
        reviewers.decide(db, **admins[0], request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
    with identity_store() as db, pytest.raises(ValueError):
        reviewers.stage(db, organization_id="a", issuer=ISSUER, subject="new")
    with identity_store() as db:
        assert db.get(PendingReviewer, staged) is not None


def test_disable_audit_failure_keeps_reviewer_session_valid(identity_store, admins, staged, monkeypatch):
    with identity_store() as db:
        uid = reviewers.decide(db, **admins[0], request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
    reviewer = login(identity_store, "a", SUBJECT, "REVIEWER", 1)

    def fail(*args, **kwargs):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(reviewers, "append_audit", fail)
    with identity_store() as db, pytest.raises(RuntimeError):
        reviewers.disable(db, **admins[0], user_id=uid)
    with identity_store() as db, sessions.session_scope(db, reviewer["token"]) as scope:
        assert scope[:2] == ("a", "REVIEWER")


@pytest.mark.parametrize("age,allowed", [
    (timedelta(seconds=-1), False),
    (timedelta(0), True),
    (timedelta(hours=24, microseconds=-1), True),
    (timedelta(hours=24), False),
    (timedelta(hours=25), False),
])
def test_review_window_is_enforced_at_decision(identity_store, admins, staged, monkeypatch, age, allowed):
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    monkeypatch.setattr(reviewers, "utcnow", lambda: now)
    with identity_store.begin() as db:
        db.get(PendingReviewer, staged).created_at = now - age
    with identity_store() as db:
        if allowed:
            assert reviewers.decide(db, **admins[0], request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
        else:
            for approve in (True, False):
                with pytest.raises(HTTPException) as error:
                    reviewers.decide(db, **admins[0], request_id=staged, approve=approve, verified_identity=(ISSUER, SUBJECT))
                assert error.value.status_code == 404
            assert db.get(PendingReviewer, staged) is not None
            assert sessions.login_generation(db, "a") == 0
            assert db.scalar(select(UserIdentity.id).where(UserIdentity.subject == SUBJECT)) is None


def test_queue_is_bounded_scoped_and_minimized(identity_store, admins, monkeypatch):
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    monkeypatch.setattr(reviewers, "utcnow", lambda: now)
    with identity_store.begin() as db:
        for index in range(7):
            db.add(PendingReviewer(id=f"item-{index}", organization_id="a", issuer=ISSUER,
                                   subject=f"sensitive-{index}", created_at=now - timedelta(hours=index)))
        for org, hours in [("a", 24), ("a", -1), ("b", 12)]:
            db.add(PendingReviewer(organization_id=org, issuer=ISSUER, subject=f"hidden-{hours}",
                                   created_at=now - timedelta(hours=hours)))
    with identity_store() as db:
        summary = reviewers.pending_summary(db, "a")
        assert summary == {"items": [
            {"request_id": f"item-{i}", "expires_at": (now + timedelta(hours=24-i)).isoformat()}
            for i in range(6, 1, -1)
        ], "has_more": True}
        assert len(reviewers.pending_summary(db, "b")["items"]) == 1


def test_request_outcome_tracks_decisions_and_disablement(identity_store, admins, staged, monkeypatch, capsys):
    monkeypatch.setattr(reviewers, "SessionLocal", identity_store)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    args = ["--organization", "a", "--confirm-organization", "a", "--request-outcome"]

    def lookup(key, *options):
        reviewers.main(args + [key, *options])
        return json.loads(capsys.readouterr().out)

    initial = lookup(staged)
    seq = initial["verified_through"]
    assert initial == {"outcome": "staged", "event_sequence": seq, "verified_through": seq}
    with identity_store() as db:
        uid = reviewers.decide(db, **admins[0], request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
        second = reviewers.stage(db, organization_id="a", issuer=ISSUER, subject="second")
        reviewers.decide(db, **admins[0], request_id=second, approve=False)
        reviewers.disable(db, **admins[0], user_id=uid)
    assert lookup(staged) == {
        "outcome": "approved", "user_id": uid, "event_sequence": seq + 1,
        "disabled_sequence": seq + 4, "verified_through": seq + 4,
    }
    assert lookup(second) == {"outcome": "rejected", "event_sequence": seq + 3, "verified_through": seq + 4}
    with identity_store() as db:
        admin = "user:" + db.scalar(select(UserIdentity.id).where(UserIdentity.subject == "a"))
    host = reviewers._host_actor()
    assert lookup(staged, "--include-actors")["actors"] == [
        {"sequence": seq, "event": "reviewer_staged", "operator_id": host},
        {"sequence": seq + 1, "event": "reviewer_approved", "operator_id": admin},
        {"sequence": seq + 4, "event": "reviewer_disabled", "operator_id": admin},
    ]
    assert lookup(second, "--include-actors")["actors"] == [
        {"sequence": seq + 2, "event": "reviewer_staged", "operator_id": host},
        {"sequence": seq + 3, "event": "reviewer_rejected", "operator_id": admin},
    ]


def test_outcome_actors_preserve_missing_host_and_distinct_cleanup(identity_store, admins, monkeypatch, capsys):
    monkeypatch.setattr(reviewers, "SessionLocal", identity_store)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    args = ["--organization", "a", "--confirm-organization", "a", "--include-actors"]
    with pytest.raises(SystemExit) as invalid:
        reviewers.main(args + ["--expire"])
    assert invalid.value.code == 2
    request_id = "00000000-0000-4000-8000-000000000001"
    with identity_store.begin() as db:
        reviewers.append_audit(db, "a", {"event": "reviewer_staged", "request_id": request_id})
        reviewers.append_audit(db, "a", {"event": "reviewer_expired", "request_id": request_id},
                               operator_id="host:uid:123")
    reviewers.main(args + ["--request-outcome", request_id])
    report = json.loads(capsys.readouterr().out)
    assert report["outcome"] == "expired"
    assert [row["operator_id"] for row in report["actors"]] == [None, "host:uid:123"]


def test_outcome_requires_exact_signed_head_when_requested(identity_store, admins, staged, monkeypatch, capsys, tmp_path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from app.audit_checkpoints import create_checkpoint

    monkeypatch.setattr(reviewers, "SessionLocal", identity_store)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    monkeypatch.delenv("VERITYGRID_AUDIT_CHECKPOINTS", raising=False)
    base = ["--organization", "a", "--confirm-organization", "a", "--require-checkpoint"]
    args = base + ["--request-outcome", staged, "--include-actors"]
    key = Ed25519PrivateKey.generate()
    public = tmp_path / "public.pem"
    public.write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    path = tmp_path / "checkpoint.json"

    def withheld():
        with pytest.raises(SystemExit, match="Outcome unavailable"):
            reviewers.main(args)
        assert not capsys.readouterr().out

    with pytest.raises(SystemExit) as invalid:
        reviewers.main(base + ["--expire"])
    assert invalid.value.code == 2
    withheld()
    monkeypatch.setenv("VERITYGRID_AUDIT_CHECKPOINTS", json.dumps({
        "a": {"public_key": str(public), "checkpoint": str(path), "minimum_sequence": 1},
    }))
    withheld()
    with identity_store() as db:
        uid = reviewers.decide(db, **admins[0], request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
        checkpoint = create_checkpoint(db, "a", key)
        path.write_text(checkpoint.model_dump_json())
    reviewers.main(args)
    approved = json.loads(capsys.readouterr().out)
    assert approved["checkpoint_sequence"] == approved["verified_through"] == checkpoint.body.sequence
    assert approved["user_id"] == uid
    assert approved["actors"][-1]["event"] == "reviewer_approved"
    # Sign a different next event in a transaction that rolls back on close.
    with identity_store() as db:
        reviewers.append_audit(db, "a", {"event": "other"})
        alternative = create_checkpoint(db, "a", key)
    with identity_store() as db:
        reviewers.disable(db, **admins[0], user_id=uid)
    withheld()  # The approval is covered, but the later disablement is not.
    path.write_text(alternative.model_dump_json())
    withheld()
    with identity_store() as db:
        path.write_text(create_checkpoint(db, "a", key).model_dump_json())
    reviewers.main(args)
    disabled = json.loads(capsys.readouterr().out)
    assert disabled["disabled_sequence"] == disabled["checkpoint_sequence"] == checkpoint.body.sequence + 1


def test_request_outcome_withholds_results_on_failure(identity_store, admins, staged, monkeypatch, capsys):
    monkeypatch.setattr(reviewers, "SessionLocal", identity_store)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    with identity_store() as db:
        reviewers.decide(db, **admins[0], request_id=staged, approve=True, verified_identity=(ISSUER, SUBJECT))
        later = reviewers.stage(db, organization_id="a", issuer=ISSUER, subject="later")
    with identity_store.begin() as db:
        tail = db.scalar(select(AuditRecord).where(AuditRecord.organization_id == "a")
                         .order_by(AuditRecord.sequence.desc()))
        tail.payload = {"event": "changed", "request_id": later}
    for org, key in [("b", staged), ("a", ""), ("a", staged)]:
        with pytest.raises(SystemExit):
            reviewers.main(["--organization", org, "--confirm-organization", org, "--request-outcome", key,
                            "--include-actors"])
        assert not capsys.readouterr().out


def test_onboarding_preflight_scopes_checks_and_omits_candidates(identity_store, admins, monkeypatch, capsys):
    monkeypatch.setattr(reviewers, "SessionLocal", identity_store)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    monkeypatch.setattr(reviewers, "_host_actor", lambda: "host:uid:123")
    now = utcnow()
    monkeypatch.setattr(reviewers, "utcnow", lambda: now)
    args = ["--organization", "a", "--confirm-organization", "a", "--preflight-issuer"]
    other = "https://other.example"
    with identity_store.begin() as db:
        db.add(PendingReviewer(organization_id="b", issuer=other, subject="private", created_at=now))
        db.add(PendingReviewer(organization_id="a", issuer=ISSUER, subject=SUBJECT, created_at=now))
    reviewers.main(args + [ISSUER])
    clear = {"host_actor": "host:uid:123", "review_window_seconds": 86400, "active_admin_for_issuer": True,
             "expired_count": 0, "future_count": 0, "eligible_other_issuer_count": 0}
    assert json.loads(capsys.readouterr().out) == clear

    def findings(issuer):
        with pytest.raises(SystemExit) as error:
            reviewers.main(args + [issuer])
        assert error.value.code == 3
        return json.loads(capsys.readouterr().out)

    assert findings(other) == {**clear, "active_admin_for_issuer": False, "eligible_other_issuer_count": 1}
    with identity_store.begin() as db:
        for age in (-1, 86399, 86400):
            db.add(PendingReviewer(organization_id="a", issuer=other, subject=str(age),
                                   created_at=now - timedelta(seconds=age)))
        db.scalar(select(UserIdentity).where(UserIdentity.subject == "a")).disabled_at = now
    assert findings(ISSUER) == {**clear, "active_admin_for_issuer": False, "expired_count": 1,
                                "future_count": 1, "eligible_other_issuer_count": 1}
    with identity_store() as db:
        assert len(db.scalars(select(PendingReviewer)).all()) == 5
        assert db.scalar(select(AuditRecord).where(AuditRecord.payload["event"].as_string() == "reviewer_expired")) is None


def test_onboarding_preflight_fails_without_attribution(identity_store, monkeypatch, capsys):
    monkeypatch.setattr(reviewers, "SessionLocal", identity_store)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")

    def unavailable():
        raise OSError("private host information")

    monkeypatch.setattr(reviewers, "_host_actor", unavailable)
    for org, issuer in [("missing", ISSUER), ("a", "http://invalid"), ("a", ISSUER)]:
        args = ["--organization", org, "--confirm-organization", org, "--preflight-issuer", issuer]
        with pytest.raises(SystemExit, match="Reviewer operation failed") as error:
            reviewers.main(args)
        assert "private" not in str(error.value)
        assert not capsys.readouterr().out


def test_cleanup_status_reports_full_scoped_backlog(identity_store, monkeypatch, capsys):
    monkeypatch.setattr(reviewers, "SessionLocal", identity_store)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    monkeypatch.setattr(reviewers, "CLEANUP_LIMIT", 1)
    now = utcnow()
    monkeypatch.setattr(reviewers, "utcnow", lambda: now)
    args = ["--cleanup-status", "--organization", "a", "--confirm-organization", "a"]
    with identity_store.begin() as db:
        for org, seconds in [("b", 900), ("a", -1), ("a", -100000)]:
            db.add(PendingReviewer(organization_id=org, issuer=ISSUER, subject=str(seconds),
                                   created_at=now - reviewers.REVIEW_WINDOW - timedelta(seconds=seconds)))
    reviewers.main(args)
    assert json.loads(capsys.readouterr().out) == {
        "expired_count": 0, "oldest_overdue_seconds": None, "batch_limit": 1,
    }
    with identity_store.begin() as db:
        for seconds in (0, 65):
            db.add(PendingReviewer(organization_id="a", issuer=ISSUER, subject=str(seconds),
                                   created_at=now - reviewers.REVIEW_WINDOW - timedelta(seconds=seconds)))
    for _ in range(2):
        with pytest.raises(SystemExit) as result:
            reviewers.main(args)
        assert result.value.code == 3
        assert json.loads(capsys.readouterr().out) == {
            "expired_count": 2, "oldest_overdue_seconds": 65, "batch_limit": 1,
        }
    with identity_store() as db:
        assert db.scalar(select(AuditRecord)) is None
    with pytest.raises(SystemExit) as error:
        reviewers.main(["--cleanup-status", "--organization", "missing", "--confirm-organization", "missing"])
    assert error.value.code != 3
    assert not capsys.readouterr().out


def test_cleanup_metrics_only_publish_successful_scoped_checks(identity_store, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(reviewers, "SessionLocal", identity_store)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    now = utcnow()
    monkeypatch.setattr(reviewers, "utcnow", lambda: now)
    directory = tmp_path / "metrics"
    directory.mkdir()
    args = ["--organization", "a", "--confirm-organization", "a", "--metrics-dir", str(directory)]
    path = directory / "veritygrid_reviewer_cleanup.prom"
    with identity_store.begin() as db:
        db.add(PendingReviewer(organization_id="b", issuer=ISSUER, subject="private",
                               created_at=now - timedelta(days=2)))
    reviewers.main(args + ["--cleanup-status"])
    assert json.loads(capsys.readouterr().out)["oldest_overdue_seconds"] is None
    assert "veritygrid_reviewer_cleanup_oldest_overdue_seconds 0\n" in path.read_text()
    with identity_store.begin() as db:
        db.add(PendingReviewer(organization_id="a", issuer=ISSUER, subject=SUBJECT,
                               created_at=now - reviewers.REVIEW_WINDOW - timedelta(seconds=61)))
    with pytest.raises(SystemExit) as backlog:
        reviewers.main(args + ["--cleanup-status"])
    assert backlog.value.code == 3
    assert json.loads(capsys.readouterr().out)["expired_count"] == 1
    snapshot = path.read_text()
    assert [line for line in snapshot.splitlines() if not line.startswith("#")] == [
        f"veritygrid_reviewer_cleanup_last_check_timestamp_seconds {int(now.timestamp())}",
        "veritygrid_reviewer_cleanup_expired_count 1",
        "veritygrid_reviewer_cleanup_oldest_overdue_seconds 61",
        f"veritygrid_reviewer_cleanup_batch_limit {reviewers.CLEANUP_LIMIT}",
    ]
    with pytest.raises(SystemExit) as invalid:
        reviewers.main(args + ["--expire"])
    assert invalid.value.code == 2

    def fail_replace(*args):
        raise PermissionError("private directory")

    monkeypatch.setattr(reviewers.Path, "replace", fail_replace)
    with pytest.raises(SystemExit, match="Cannot publish reviewer cleanup metrics"):
        reviewers.main(args + ["--cleanup-status"])
    assert not capsys.readouterr().out
    assert list(directory.iterdir()) == [path] and path.read_text() == snapshot
    with identity_store() as db:
        assert len(db.scalars(select(PendingReviewer)).all()) == 2
        assert db.scalar(select(AuditRecord)) is None


def test_expiry_cleanup_confirmation_audit_and_restage(identity_store, admins, monkeypatch, capsys):
    monkeypatch.setattr(reviewers, "SessionLocal", identity_store)
    monkeypatch.setenv("VERITYGRID_DATABASE_URL", "fixture")
    monkeypatch.setenv("USERNAME", "untrusted-override")
    monkeypatch.setenv("USER", "untrusted-override")
    with identity_store() as db:
        first = reviewers.stage(db, organization_id="a", issuer=ISSUER, subject=SUBJECT)
        other = reviewers.stage(db, organization_id="b", issuer=ISSUER, subject="other")
    now = utcnow()
    monkeypatch.setattr(reviewers, "utcnow", lambda: now)
    with identity_store.begin() as db:
        for key in (first, other):
            db.get(PendingReviewer, key).created_at = now - reviewers.REVIEW_WINDOW
    args = ["--organization", "a", "--confirm-organization"]
    with pytest.raises(SystemExit):
        reviewers.main(args + ["b", "--expire"])
    reviewers.main(args + ["a", "--preview-expired"])
    assert "Eligible = 1" in capsys.readouterr().out
    with identity_store() as db:
        assert db.get(PendingReviewer, first) is not None
    reviewers.main(args + ["a", "--expire"])
    assert "Removed = 1" in capsys.readouterr().out
    with identity_store() as db:
        assert reviewers.expire(db, organization_id="a", apply=True) == 0
        assert reviewers.stage(db, organization_id="a", issuer=ISSUER, subject=SUBJECT) != first
        assert reviewers.request_outcome(db, organization_id="a", request_id=first)["outcome"] == "expired"
        assert db.get(PendingReviewer, other) is not None
        events = [e for e in db.scalars(select(AuditRecord.payload).order_by(AuditRecord.sequence))
                  if e.get("request_id") == first]
        assert [e["event"] for e in events] == ["reviewer_staged", "reviewer_expired"]
        assert all(e["operator_id"].startswith("host:") for e in events)
        assert "untrusted-override" not in str(events) and SUBJECT not in str(events)
        assert verify_audit_chain(db, "a") and verify_audit_chain(db, "b")


def test_cleanup_batch_rolls_back_with_audit_failure(identity_store, admins, monkeypatch):
    with identity_store.begin() as db:
        for index in range(3):
            db.add(PendingReviewer(organization_id="a", issuer=ISSUER, subject=str(index),
                                   created_at=utcnow() - timedelta(days=2)))
    original = reviewers.append_audit
    attempts = []

    def fail_second(*args, **kwargs):
        attempts.append(True)
        if len(attempts) == 2:
            raise RuntimeError("audit unavailable")
        return original(*args, **kwargs)

    monkeypatch.setattr(reviewers, "CLEANUP_LIMIT", 2)
    monkeypatch.setattr(reviewers, "append_audit", fail_second)
    with identity_store() as db, pytest.raises(RuntimeError):
        reviewers.expire(db, organization_id="a", apply=True)
    monkeypatch.setattr(reviewers, "append_audit", original)
    with identity_store() as db:
        assert reviewers.expire(db, organization_id="a", apply=True) == 2
        assert reviewers.expire(db, organization_id="a", apply=True) == 1
        assert verify_audit_chain(db, "a")
