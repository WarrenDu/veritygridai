from fastapi.testclient import TestClient
import pytest

from app.db import Base, SessionLocal, engine
from app.environment import SyntheticRefundEnvironment
from app.main import _environment
import app.main as main_module


@pytest.fixture(autouse=True)
def reset_demo_state():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    main_module._environment = SyntheticRefundEnvironment()
    yield


def client() -> TestClient:
    return TestClient(main_module.app)


def test_permitted_refund_executes_successfully():
    with client() as test_client:
        response = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-permitted",
            "session_id": "session-1",
            "credential": "demo-secret-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "50.00"},
            "idempotency_key": "refund-permitted-1",
        })
        assert response.status_code == 200
        body = response.json()
        assert body["decision"] == "ALLOW"
        assert body["execution_status"] == "SUCCEEDED"
        assert body["execution"]["amount"] == "50.00"


def test_unauthorized_refund_is_blocked_and_never_executes():
    before = len(main_module._environment.refunds.get("ORDER-1024", []))
    with client() as test_client:
        response = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-unauthorized",
            "session_id": "session-2",
            "credential": "demo-secret-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "50.00"},
            "idempotency_key": "refund-unauthorized-1",
        })
        assert response.status_code == 200
        body = response.json()
        assert body["decision"] == "BLOCK"
        assert body["execution_status"] == "BLOCKED"
    assert len(main_module._environment.refunds.get("ORDER-1024", [])) == before


def test_refund_requires_approval_before_execution():
    with client() as test_client:
        initial = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-approval",
            "session_id": "session-3",
            "credential": "demo-secret-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
            "idempotency_key": "refund-approval-1",
        })
        assert initial.json()["decision"] == "REQUIRE_APPROVAL"
        approval_id = initial.json()["approval_id"]

        approved = test_client.post(
            f"/api/v1/approvals/{approval_id}/approve",
            params={"organization_id": "demo-org"},
        )
        assert approved.status_code == 200

        executed = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-approval",
            "session_id": "session-3",
            "credential": "demo-secret-key-123456",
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
            "credential": "demo-secret-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
            "idempotency_key": "refund-approval-1",
            "approval_id": approval_id,
        })
        assert replay.json()["execution_status"] == "SUCCEEDED"


def test_audit_chain_is_valid():
    with client() as test_client:
        test_client.post("/api/v1/verify", json={
            "organization_id": "demo-org",
            "agent_id": "agent-permitted",
            "session_id": "session-audit",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "25.00"},
        })
        response = test_client.get("/api/v1/audit/verify", params={"organization_id": "demo-org"})
        assert response.json()["valid"] is True
