from os import getenv
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema
from app import db
from app.environment import SyntheticRefundEnvironment
import app.main as main_module


REVIEWER = {"Authorization": "Bearer " + "reviewer-fixture-token-123456789012"}
ADMIN = {"Authorization": "Bearer " + "admin-fixture-token-123456789012345"}


@pytest.fixture
def gateway_database(tmp_path):
    url = getenv("VERITYGRID_TEST_POSTGRES_URL")
    if not url:
        engine = create_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
        try:
            yield engine
        finally:
            engine.dispose()
        return

    schema = f"vg_test_{uuid4().hex}"
    admin_engine = db.create_database_engine(url)
    engine = db.create_database_engine(url)
    with admin_engine.begin() as connection:
        connection.execute(CreateSchema(schema))

    @event.listens_for(engine, "connect")
    def set_search_path(driver_connection, _):
        with driver_connection.cursor() as cursor:
            cursor.execute(f'SET search_path TO "{schema}"')
        driver_connection.commit()

    try:
        config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            command.check(config)
        yield engine
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin_engine.dispose()


@pytest.fixture(autouse=True)
def reset_demo_state(gateway_database, monkeypatch):
    engine = gateway_database
    monkeypatch.setattr(main_module, "engine", engine)
    monkeypatch.setattr(main_module, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(db, "SessionLocal", main_module.SessionLocal)
    monkeypatch.setattr(main_module, "_environment", SyntheticRefundEnvironment())
    monkeypatch.delenv("VERITYGRID_OPERATOR_IDENTITIES", raising=False)
    monkeypatch.setenv("VERITYGRID_DEMO_REVIEWER_TOKEN", REVIEWER["Authorization"].split()[1])
    monkeypatch.setenv("VERITYGRID_DEMO_ADMIN_TOKEN", ADMIN["Authorization"].split()[1])


def client() -> TestClient:
    return TestClient(main_module.app)


def test_deployment_operators_are_tenant_scoped_and_audited(monkeypatch):
    import json
    from datetime import timedelta
    from hashlib import sha256

    from app.models import ApprovalRequest, utcnow

    admin_token = "deployment-admin-fixture-1234567890"
    reviewer_token = "deployment-reviewer-fixture-1234567890"
    identities = [
        {
            "id": identity_id,
            "organization_id": organization_id,
            "role": role,
            "token_sha256": sha256(token.encode()).hexdigest(),
            "expires_at": (utcnow() + timedelta(days=1)).isoformat(),
        }
        for identity_id, organization_id, role, token in (
            ("deploy-admin", "deploy-org", "ADMIN", admin_token),
            ("deploy-reviewer", "deploy-org", "REVIEWER", reviewer_token),
            ("other-admin", "other-org", "ADMIN", "other-admin-fixture-token-1234567890"),
        )
    ]
    monkeypatch.setenv("VERITYGRID_OPERATOR_IDENTITIES", json.dumps(identities))
    admin = {"Authorization": f"Bearer {admin_token}"}
    reviewer = {"Authorization": f"Bearer {reviewer_token}"}
    agents = "/api/v1/agents?organization_id=deploy-org"

    with client() as test_client:
        assert test_client.get(agents, headers=admin).json() == []
        assert test_client.get(agents, headers=reviewer).status_code == 401
        assert test_client.get("/api/v1/agents?organization_id=other-org", headers=admin).status_code == 401
        assert test_client.get("/api/v1/agents?organization_id=demo-org", headers=ADMIN).status_code == 401
        registration = test_client.post("/api/v1/agents", headers=admin, json={
            "organization_id": "deploy-org", "name": "Deployment agent", "credential": "test-agent-credential-12345",
        })
        assert registration.status_code == 200
        with db.SessionLocal.begin() as session:
            approval = ApprovalRequest(
                organization_id="deploy-org", agent_id=registration.json()["id"], session_id="deploy-session",
                tool_name="issue_refund", action_parameters={}, action_fingerprint="a" * 64,
                policy_version="deploy-policy", expires_at=utcnow() + timedelta(minutes=5),
            )
            session.add(approval)
            session.flush()
            path = f"/api/v1/approvals/{approval.id}/approve?organization_id=deploy-org"
        assert test_client.post(path, headers=admin).status_code == 401
        assert test_client.post(path, headers=reviewer).json()["status"] == "APPROVED"
        audit = test_client.get("/api/v1/audit/records?organization_id=deploy-org", headers=admin)
        assert [item["payload"]["operator_id"] for item in audit.json()] == ["deploy-admin", "deploy-reviewer"]
        assert admin_token not in audit.text and reviewer_token not in audit.text
        assert test_client.get("/api/v1/audit/verify?organization_id=deploy-org", headers=admin).json()["valid"]


def test_deployment_startup_rejects_active_public_demo_credentials(monkeypatch):
    monkeypatch.delenv("VERITYGRID_OPERATOR_IDENTITIES", raising=False)
    with client():
        pass
    monkeypatch.setenv("VERITYGRID_OPERATOR_IDENTITIES", "[]")
    with pytest.raises(RuntimeError, match="active public demo credentials"):
        with client():
            pytest.fail("Deployment startup should refuse active public demo credentials")


def test_permitted_refund_executes_successfully():
    with client() as test_client:
        response = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-permitted",
            "session_id": "session-1",
            "credential": "demo-permitted-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "50.00"},
            "idempotency_key": "refund-permitted-1",
        })
        assert response.status_code == 200
        body = response.json()
        assert body["decision"] == "ALLOW"
        assert body["execution_status"] == "SUCCEEDED"
        assert body["execution"]["amount"] == "50.00"


def test_unauthorized_refund_is_blocked_and_never_executes(monkeypatch):
    def unexpected_dispatch(*args):
        pytest.fail("A blocked request invoked the refund tool")

    monkeypatch.setattr(main_module._environment, "execute_refund", unexpected_dispatch)
    with client() as test_client:
        response = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-unauthorized",
            "session_id": "session-2",
            "credential": "demo-unauthorized-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "50.00"},
            "idempotency_key": "refund-unauthorized-1",
        })
        assert response.status_code == 200
        body = response.json()
        assert body["decision"] == "BLOCK"
        assert body["execution_status"] == "BLOCKED"


def test_refund_requires_approval_before_execution(monkeypatch):
    from unittest.mock import Mock

    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    with client() as test_client:
        initial = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-approval",
            "session_id": "session-3",
            "credential": "demo-approval-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
            "idempotency_key": "refund-approval-1",
        })
        assert initial.json()["decision"] == "REQUIRE_APPROVAL"
        approval_id = initial.json()["approval_id"]
        dispatch.assert_not_called()
        denied = test_client.post(
            f"/api/v1/approvals/{approval_id}/approve",
            params={"organization_id": "demo-org"},
            headers={"Authorization": "Bearer demo-approval-key-123456"},
        )
        assert denied.status_code == 401

        approved = test_client.post(
            f"/api/v1/approvals/{approval_id}/approve",
            params={"organization_id": "demo-org"},
            headers=REVIEWER,
        )
        assert approved.status_code == 200

        executed = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-approval",
            "session_id": "session-3",
            "credential": "demo-approval-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
            "idempotency_key": "refund-approval-1",
            "approval_id": approval_id,
        })
        assert executed.json()["execution_status"] == "SUCCEEDED"
        replay = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-approval",
            "session_id": "session-3",
            "credential": "demo-approval-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
            "idempotency_key": "refund-approval-1",
            "approval_id": approval_id,
        })
        assert replay.json()["execution_status"] == "SUCCEEDED"
        dispatch.assert_called_once()
        reused = test_client.post("/api/v1/execute", json=refund_payload(
            agent="approval", amount="150.00", session_id="session-3",
            idempotency_key="another-key", approval_id=approval_id,
        ))
        assert reused.json()["reason_codes"] == ["INVALID_APPROVAL"]
        dispatch.assert_called_once()


def test_audit_chain_is_valid():
    with client() as test_client:
        test_client.post("/api/v1/verify", headers={"Authorization": "Bearer demo-permitted-key-123456"}, json={
            "organization_id": "demo-org",
            "agent_id": "agent-permitted",
            "session_id": "session-audit",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "25.00"},
        })
        response = test_client.get("/api/v1/audit/verify", params={"organization_id": "demo-org"}, headers=ADMIN)
        assert response.json()["valid"] is True

def refund_payload(agent="permitted", amount="50.00", **overrides):
    return {
        "organization_id": "demo-org",
        "agent_id": f"agent-{agent}",
        "session_id": "session-1",
        "credential": f"demo-{agent}-key-123456",
        "tool_name": "issue_refund",
        "parameters": {"order_id": "ORDER-1024", "amount": amount},
        "idempotency_key": "refund-key",
        **overrides,
    }


def test_concurrent_refunds_cannot_exceed_daily_limit():
    from concurrent.futures import ThreadPoolExecutor
    from app.models import Policy

    with client() as test_client:
        with db.SessionLocal.begin() as session:
            policy = session.query(Policy).filter_by(agent_id="agent-permitted").one()
            policy.rules = {**policy.rules, "daily_limit": "75.00"}

        def request(key):
            return test_client.post("/api/v1/execute", json=refund_payload(idempotency_key=key)).json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(request, ("first", "second")))
        assert sorted(result["execution_status"] for result in results) == ["BLOCKED", "SUCCEEDED"]
        assert any(result.get("reason_codes") == ["DAILY_LIMIT_EXCEEDED"] for result in results)


@pytest.mark.skipif(not getenv("VERITYGRID_TEST_REDIS_URL"), reason="Requires Redis")
def test_rate_limit_applies_after_authentication_and_before_gateway_writes(monkeypatch):
    from unittest.mock import Mock

    from app import rate_limit
    from app.models import ExecutionRecord, VerificationDecision

    monkeypatch.setattr(rate_limit, "_KEY_PREFIX", f"veritygrid:test:{uuid4().hex}")
    monkeypatch.setattr(main_module.settings, "redis_url", getenv("VERITYGRID_TEST_REDIS_URL"))
    monkeypatch.setattr(main_module.settings, "rate_limit_requests", 1)
    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    payload = refund_payload()
    verify_payload = {key: value for key, value in payload.items() if key not in {"credential", "idempotency_key"}}
    auth = {"Authorization": f"Bearer {payload['credential']}"}

    with client() as test_client:
        invalid = test_client.post("/api/v1/execute", json={**payload, "credential": "invalid-credential"})
        assert invalid.json()["reason_codes"] == ["INVALID_CREDENTIAL"]
        assert test_client.post("/api/v1/verify", json=verify_payload).status_code == 401
        assert test_client.post("/api/v1/verify", headers=auth, json=verify_payload).json()["decision"] == "ALLOW"
        limited_verify = test_client.post("/api/v1/verify", headers=auth, json=verify_payload)
        assert limited_verify.status_code == 429
        assert 1 <= int(limited_verify.headers["Retry-After"]) <= main_module.settings.rate_limit_window_seconds

        assert test_client.post("/api/v1/execute", json=payload).json()["execution_status"] == "SUCCEEDED"
        assert test_client.post("/api/v1/execute", json=payload).status_code == 429
        limited_execute = test_client.post("/api/v1/execute", json={**payload, "idempotency_key": "second-refund"})
        assert limited_execute.status_code == 429
        assert 1 <= int(limited_execute.headers["Retry-After"]) <= main_module.settings.rate_limit_window_seconds

    dispatch.assert_called_once()
    with db.SessionLocal() as session:
        assert session.query(ExecutionRecord).count() == 1
        assert session.query(VerificationDecision).count() == 2


def test_failed_audit_write_rolls_back_refund(monkeypatch):
    import app.gateway as gateway_module
    from app.models import ExecutionRecord, VerificationDecision

    append = gateway_module.append_audit

    def failing_append(session, organization, payload):
        if payload["event"] == "tool_executed":
            raise RuntimeError("audit unavailable")
        return append(session, organization, payload)

    with client() as test_client:
        monkeypatch.setattr(gateway_module, "append_audit", failing_append)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            test_client.post("/api/v1/execute", json=refund_payload())
        with db.SessionLocal() as session:
            assert session.query(ExecutionRecord).count() == 0
            assert session.query(VerificationDecision).count() == 0
        monkeypatch.setattr(gateway_module, "append_audit", append)
        assert test_client.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "SUCCEEDED"


def test_idempotency_key_cannot_return_another_action():
    with client() as test_client:
        assert test_client.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "SUCCEEDED"
        response = test_client.post("/api/v1/execute", json=refund_payload(amount="25.00")).json()
        assert response["reason_codes"] == ["IDEMPOTENCY_CONFLICT"]
        response = test_client.post("/api/v1/execute", json=refund_payload(agent="unauthorized")).json()
        assert response["reason_codes"] == ["IDEMPOTENCY_CONFLICT"]
        assert "execution" not in response


def test_expired_approval_cannot_dispatch(monkeypatch):
    from datetime import timedelta
    from app.models import ApprovalRequest, utcnow

    with client() as test_client:
        payload = refund_payload(agent="approval", amount="150.00")
        approval_id = test_client.post("/api/v1/execute", json=payload).json()["approval_id"]
        url = f"/api/v1/approvals/{approval_id}/approve?organization_id=demo-org"
        assert test_client.post(url, headers=REVIEWER).status_code == 200
        with db.SessionLocal.begin() as session:
            session.get(ApprovalRequest, approval_id).expires_at = utcnow() - timedelta(seconds=1)
        monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Expired approval dispatched"))
        assert test_client.post("/api/v1/execute", json={**payload, "approval_id": approval_id}).json()["reason_codes"] == ["INVALID_APPROVAL"]


def test_verification_requires_valid_tenant_credentials():
    with client() as test_client:
        payload = refund_payload(organization_id="another-tenant")
        response = test_client.post("/api/v1/verify", json=payload, headers={
            "Authorization": "Bearer demo-permitted-key-123456",
        })
        assert response.status_code == 401
        assert test_client.get("/api/v1/metrics?organization_id=another-tenant", headers=ADMIN).status_code == 401


def test_rotation_invalidates_credentials_and_approval_then_disable_revokes_access():
    with client() as api:
        agent_url = "/api/v1/agents/agent-approval"
        tenant = {"organization_id": "demo-org"}
        action = refund_payload(agent="approval", amount="150.00")
        pending = api.post("/api/v1/execute", json=action).json()
        review_url = f"/api/v1/approvals/{pending['approval_id']}/approve"
        assert api.post(review_url, params=tenant, headers=REVIEWER).status_code == 200
        assert api.post(f"{agent_url}/rotate", params=tenant, headers=REVIEWER).status_code == 401
        rotated = api.post(f"{agent_url}/rotate", params=tenant, headers=ADMIN)
        assert rotated.status_code == 200
        assert rotated.headers["Cache-Control"] == "no-store"
        key = rotated.json()["credential"]
        listed = api.get("/api/v1/agents", params=tenant, headers=ADMIN)
        assert listed.status_code == 200
        assert "credential" not in listed.text
        assert api.post("/api/v1/execute", json=action).json()["reason_codes"] == ["INVALID_CREDENTIAL"]
        action["credential"] = key
        stale = api.post("/api/v1/execute", json={**action, "approval_id": pending["approval_id"]})
        assert stale.json()["reason_codes"] == ["INVALID_APPROVAL"]
        assert api.post("/api/v1/execute", json=action).json()["decision"] == "REQUIRE_APPROVAL"
        disabled = api.post(f"{agent_url}/disable", params=tenant, headers=ADMIN)
        assert disabled.status_code == 200 and disabled.json()["active"] is False
        assert api.post("/api/v1/execute", json=action).json()["reason_codes"] == ["INVALID_CREDENTIAL"]
        assert api.post(f"{agent_url}/rotate", params=tenant, headers=ADMIN).status_code == 409


def test_policy_publication_is_versioned_and_invalidates_previous_approval(monkeypatch):
    with client() as api:
        tenant = {"organization_id": "demo-org"}
        policy_url = "/api/v1/agents/agent-approval/policies"
        action = refund_payload(agent="approval", amount="150.00")
        approval_id = api.post("/api/v1/execute", json=action).json()["approval_id"]
        assert api.post(f"/api/v1/approvals/{approval_id}/approve", params=tenant, headers=REVIEWER).status_code == 200
        publication = {"version": "approval-v2", "rules": {
            "allow_tools": ["issue_refund"], "deny_tools": [], "daily_limit": "250",
            "approval_threshold": "200",
        }}
        assert api.post(policy_url, params=tenant, headers=REVIEWER, json=publication).status_code == 401
        assert api.post(policy_url, params=tenant, headers=ADMIN, json=publication).status_code == 201
        assert api.post(policy_url, params=tenant, headers=ADMIN, json=publication).status_code == 409
        versions = api.get(policy_url, params=tenant, headers=ADMIN).json()
        assert [(version["version"], version["active"]) for version in versions] == [
            ("approval-v2", True), ("demo-approval-v1", False),
        ]
        monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Stale approval dispatched"))
        stale = api.post("/api/v1/execute", json={**action, "approval_id": approval_id})
        assert stale.json()["reason_codes"] == ["INVALID_APPROVAL"]


def test_reviewer_can_reject_with_comment_and_cannot_overwrite_decision(monkeypatch):
    with client() as api:
        tenant = {"organization_id": "demo-org"}
        action = refund_payload(agent="approval", amount="150.00")
        approval_id = api.post("/api/v1/execute", json=action).json()["approval_id"]
        url = f"/api/v1/approvals/{approval_id}"
        assert api.get("/api/v1/approvals", params=tenant, headers=ADMIN).status_code == 401
        rejected = api.post(f"{url}/reject", params=tenant, headers=REVIEWER, json={"comment": "Needs documentation"})
        assert rejected.status_code == 200
        assert api.post(f"{url}/approve", params=tenant, headers=REVIEWER).status_code == 404
        history = api.get("/api/v1/approvals", params=tenant, headers=REVIEWER).json()
        assert history[0]["status"] == "REJECTED"
        assert history[0]["comment"] == "Needs documentation"
        assert history[0]["parameters"] == action["parameters"]
        details = api.get(url, params=tenant, headers=REVIEWER).json()
        assert details["policy_rules"]["approval_threshold"] == "100.00"
        monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Rejected action dispatched"))
        assert api.post("/api/v1/execute", json={**action, "approval_id": approval_id}).json()["reason_codes"] == ["INVALID_APPROVAL"]


def test_policy_preview_writes_no_audit_or_execution_data(monkeypatch):
    from app.models import ApprovalRequest, AuditRecord, ExecutionRecord, VerificationDecision

    with client() as api:
        monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Preview dispatched"))
        response = api.post(
            "/api/v1/agents/agent-permitted/policies/preview?organization_id=demo-org",
            headers=ADMIN,
            json={"tool": "issue_refund", "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
                  "rules": {"allow_tools": ["issue_refund"], "deny_tools": [],
                            "approval_threshold": "100", "daily_limit": "200"}},
        )
        assert response.status_code == 200
        assert response.json()["decision"] == "REQUIRE_APPROVAL"
        with db.SessionLocal() as session:
            for model in (ApprovalRequest, AuditRecord, ExecutionRecord, VerificationDecision):
                assert session.query(model).count() == 0


def test_admin_audit_pagination_returns_redacted_events():
    with client() as api:
        action = refund_payload()
        assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
        url = "/api/v1/audit/records?organization_id=demo-org&limit=1"
        assert api.get(url, headers=REVIEWER).status_code == 401
        first = api.get(url, headers=ADMIN).json()
        second_response = api.get(f"{url}&after_sequence={first[0]['sequence']}", headers=ADMIN)
        second = second_response.json()
        assert len(first) == len(second) == 1
        assert second[0]["previous_hash"] == first[0]["record_hash"]
        assert first[0]["payload"]["event"] == "verification"
        assert second[0]["payload"]["event"] == "tool_executed"
        assert action["credential"] not in second_response.text


def test_credential_scope_and_expiration_gate_both_routes(monkeypatch):
    from app.models import CredentialGrant, utcnow

    with client() as api:
        monkeypatch.setattr(main_module._environment, "execute_refund",
                            lambda *_: pytest.fail("Out-of-scope credential dispatched"))
        rotated = api.post(
            "/api/v1/agents/agent-permitted/rotate?organization_id=demo-org",
            headers=ADMIN, json={"scopes": ["verify"], "expires_in_hours": 1},
        )
        assert rotated.status_code == 200
        assert rotated.json()["scopes"] == ["verify"]
        action = refund_payload(credential=rotated.json()["credential"])
        headers = {"Authorization": f"Bearer {action['credential']}"}
        assert api.post("/api/v1/verify", json=action, headers=headers).json()["decision"] == "ALLOW"
        assert api.post("/api/v1/execute", json=action).json()["reason_codes"] == ["INVALID_CREDENTIAL"]
        with db.SessionLocal.begin() as session:
            session.get(CredentialGrant, "agent-permitted").expires_at = utcnow()
        assert api.post("/api/v1/verify", json=action, headers=headers).status_code == 401


def test_expired_execute_credential_cannot_retrieve_cached_result():
    from app.models import CredentialGrant, utcnow

    with client() as api:
        rotated = api.post(
            "/api/v1/agents/agent-permitted/rotate?organization_id=demo-org",
            headers=ADMIN, json={"scopes": ["execute"]},
        )
        assert rotated.status_code == 200
        action = refund_payload(credential=rotated.json()["credential"])
        assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
        with db.SessionLocal.begin() as session:
            session.get(CredentialGrant, "agent-permitted").expires_at = utcnow()
        response = api.post("/api/v1/execute", json=action).json()
        assert response["reason_codes"] == ["INVALID_CREDENTIAL"]
        assert "execution" not in response


def test_admin_can_page_agent_activity_without_exposing_credentials_or_other_agents():
    with client() as api:
        tenant = {"organization_id": "demo-org"}
        action = refund_payload(agent="approval", amount="150.00")
        pending = api.post("/api/v1/execute", json=action).json()
        approval_id = pending["approval_id"]
        assert api.post(f"/api/v1/approvals/{approval_id}/approve", params=tenant, headers=REVIEWER).status_code == 200
        assert api.post("/api/v1/execute", json={**action, "approval_id": approval_id}).json()["execution_status"] == "SUCCEEDED"
        assert api.post("/api/v1/execute", json=refund_payload(agent="unauthorized")).json()["decision"] == "BLOCK"
        rotated = api.post("/api/v1/agents/agent-approval/rotate", params=tenant, headers=ADMIN).json()
        url = "/api/v1/agents/agent-approval/activity"
        assert api.get(url, params=tenant, headers=REVIEWER).status_code == 401
        assert api.get(url, params={"organization_id": "other"}, headers=ADMIN).status_code == 401
        first = api.get(url, params={**tenant, "limit": 2}, headers=ADMIN)
        second = api.get(url, params={**tenant, "limit": 3, "offset": 2}, headers=ADMIN)
        assert first.status_code == second.status_code == 200
        history = first.json() + second.json()
        assert [item["kind"] for item in history] == [
            "credential", "execution", "verification", "approval", "verification",
        ]
        assert history[3]["id"] == approval_id and history[3]["outcome"] == "APPROVED"
        assert len({item["id"] for item in history}) == 5
        assert rotated["credential"] not in first.text + second.text
        assert "parameters" not in first.text + second.text
