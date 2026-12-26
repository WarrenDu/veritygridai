from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest

from veritygrid import ApprovalRequest, VerityGrid, VerityGridError


REFUND = {
    "id": "request", "agent_id": "other-agent", "session_id": "session", "tool_name": "issue_refund",
    "tool_version": "1", "side_effect": "financial", "approval_reason": "HUMAN_APPROVAL_REQUIRED",
    "parameters": {"order_id": "ORDER-1024", "amount": "150.25"}, "policy_version": "p1",
    "status": "PENDING", "comment": None, "created_at": "2026-12-10T07:00:00-05:00",
    "expires_at": "2026-12-10T12:15:00Z", "consumed_at": None,
}


def client(handler):
    return VerityGrid("agent-secret", organization_id="org", agent_id="agent", session_id="private",
                      transport=httpx.MockTransport(handler))


def test_reviewer_queue_and_legacy_history():
    calls = []
    legacy = dict(REFUND, status="EXPIRED", tool_version=None, side_effect=None, approval_reason=None)

    def respond(request):
        assert request.method == "GET" and request.url.path == "/api/v1/approvals" and not request.content
        assert request.headers["Authorization"] == "Bearer reviewer"
        calls.append(dict(request.url.params))
        return httpx.Response(200, json=[[REFUND], [legacy], []][len(calls) - 1])

    with client(respond) as sdk:
        item, = sdk.list_approvals(reviewer_token="reviewer", pending_only=True, limit=1, offset=2)
        assert isinstance(item, ApprovalRequest) and item.amount == Decimal("150.25")
        assert item.created_at == datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        old, = sdk.list_approvals(reviewer_token="reviewer")
        assert old.tool_version is None and old.status == "EXPIRED"
        assert sdk.list_approvals(reviewer_token="reviewer", offset=50) == []
    assert calls == [
        {"organization_id": "org", "limit": "1", "offset": "2", "pending_only": "true"},
        {"organization_id": "org", "limit": "50", "offset": "0", "pending_only": "false"},
        {"organization_id": "org", "limit": "50", "offset": "50", "pending_only": "false"},
    ]


@pytest.mark.parametrize("change", [
    {"status": "REJECTED"}, {"status": "EXPIRED"}, {"status": "UNKNOWN"}, {"id": "request"},
    {"tool_name": "unknown"}, {"tool_version": "2"}, {"side_effect": "read_only"},
    {"parameters": {"order_id": "ORDER-1", "amount": "0.00"}}, {"parameters": {}},
    {"approval_reason": None}, {"created_at": "invalid"}, {"expires_at": "2026-12-10T11:59:00Z"},
    {"consumed_at": "2026-12-10T12:10:00Z"}, {"comment": {}}, {"policy_rules": "private"},
])
def test_bad_pending_row_rejects_entire_page(change):
    rows = [REFUND, {**REFUND, "id": "second", **change}]
    with client(lambda _: httpx.Response(200, json=rows)) as sdk:
        with pytest.raises(VerityGridError, match="^Invalid approval page$"):
            sdk.list_approvals(reviewer_token="reviewer", pending_only=True)


@pytest.mark.parametrize("options", [{"reviewer_token": " "}, {"pending_only": 1}, {"limit": 101}, {"offset": -1}])
def test_invalid_queue_request_not_sent(options):
    with client(lambda _: pytest.fail("Unexpected dispatch")) as sdk, pytest.raises(ValueError):
        sdk.list_approvals(**{"reviewer_token": "reviewer", **options})


def test_reviewer_denial_does_not_retry_with_agent_credentials():
    calls = []

    def deny(request):
        calls.append(request.headers.get("Authorization"))
        return httpx.Response(401)

    with client(deny) as sdk, pytest.raises(VerityGridError) as error:
        sdk.list_approvals(reviewer_token="reviewer")
    assert error.value.status_code == 401 and calls == ["Bearer reviewer"]
