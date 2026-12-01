import json

import httpx
import pytest

from veritygrid import VerityGrid, VerityGridError


def client(handler):
    return VerityGrid(
        "demo-approval-key-123456",
        organization_id="demo-org",
        agent_id="agent-approval",
        session_id="sdk-test",
        transport=httpx.MockTransport(handler),
    )


def test_approval_retry_preserves_action_and_idempotency_key():
    requests = []

    def gateway(request):
        assert request.url.path == "/api/v1/execute"
        payload = json.loads(request.content)
        requests.append(payload)
        if payload["approval_id"] is None:
            return httpx.Response(200, json={
                "decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED", "approval_id": "review-1",
            })
        return httpx.Response(200, json={"decision": "ALLOW", "execution_status": "SUCCEEDED"})

    action = {
        "tool": "issue_refund",
        "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
        "idempotency_key": "refund-1024",
    }
    with client(gateway) as sdk:
        pending = sdk.execute(**action)
        assert pending.decision == "REQUIRE_APPROVAL"
        assert sdk.execute(**action, approval_id=pending.approval_id).execution_status == "SUCCEEDED"

    assert requests[1] == {**requests[0], "approval_id": "review-1"}
    assert requests[0]["idempotency_key"] == "refund-1024"
    assert requests[0]["agent_id"] == "agent-approval"


def test_verify_calls_advisory_route_with_bearer_credential():
    def gateway(request):
        assert request.url.path == "/api/v1/verify"
        assert request.headers["Authorization"] == "Bearer demo-approval-key-123456"
        assert "credential" not in json.loads(request.content)
        return httpx.Response(200, json={"decision": "BLOCK"})

    with client(gateway) as sdk:
        result = sdk.verify(tool="issue_refund", parameters={})
        assert result.decision == "BLOCK"
        assert result.execution_status is None


def test_timeout_is_explicit_and_no_automatic_retry_occurs():
    calls = []

    def gateway(request):
        calls.append(request)
        raise httpx.ReadTimeout("timed out")

    with client(gateway) as sdk:
        with pytest.raises(VerityGridError, match="Could not confirm"):
            sdk.execute(tool="issue_refund", parameters={}, idempotency_key="original-key")
    assert len(calls) == 1


def test_http_error_preserves_status_without_echoing_response():
    with client(lambda _: httpx.Response(401, text="sensitive error detail")) as sdk:
        with pytest.raises(VerityGridError) as error:
            sdk.verify(tool="issue_refund", parameters={})
    assert error.value.status_code == 401
    assert "sensitive error detail" not in str(error.value)


def test_audit_pagination_uses_operator_credential():
    def gateway(request):
        assert request.method == "GET"
        assert request.url.path == "/api/v1/audit/records"
        assert dict(request.url.params) == {
            "organization_id": "demo-org", "after_sequence": "7", "limit": "1",
        }
        assert request.headers["Authorization"] == "Bearer operator-test"
        return httpx.Response(200, json=[{"sequence": 8}])

    with client(gateway) as sdk:
        assert sdk.audit_records(admin_token="operator-test", after_sequence=7, limit=1) == [{"sequence": 8}]
