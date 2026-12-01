from fastapi.testclient import TestClient
import pytest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app import db
from app.environment import SyntheticRefundEnvironment
import app.main as main_module


REVIEWER = {"Authorization": "Bearer " + "reviewer-fixture-token-123456789012"}
ADMIN = {"Authorization": "Bearer " + "admin-fixture-token-123456789012345"}


@pytest.fixture(autouse=True)
def reset_demo_state(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    monkeypatch.setattr(main_module, "engine", engine)
    monkeypatch.setattr(main_module, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(db, "SessionLocal", main_module.SessionLocal)
    monkeypatch.setattr(main_module, "_environment", SyntheticRefundEnvironment())
    monkeypatch.setenv("VERITYGRID_DEMO_REVIEWER_TOKEN", REVIEWER["Authorization"].split()[1])
    monkeypatch.setenv("VERITYGRID_DEMO_ADMIN_TOKEN", ADMIN["Authorization"].split()[1])
    yield
    engine.dispose()


def client() -> TestClient:
    return TestClient(main_module.app)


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
