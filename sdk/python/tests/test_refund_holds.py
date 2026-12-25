from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest

from veritygrid import RefundHold, VerityGrid, VerityGridError


HOLD = {
    "operation_id": "operation-1", "agent_id": "other-agent", "adapter_id": "fixture",
    "order_id": "ORDER-1024", "amount": "50.25", "decision_id": "decision-1",
    "reserved_at": "2026-12-01T12:00:00-06:00",
}


def client(handler):
    return VerityGrid("agent-key", organization_id="org", agent_id="agent", session_id="private",
                      transport=httpx.MockTransport(handler))


def test_open_holds_use_organization_and_admin_only():
    calls = []

    def respond(request):
        assert request.method == "GET" and request.url.path == "/api/v1/refund-holds"
        assert request.headers["Authorization"] == "Bearer admin" and not request.content
        calls.append(dict(request.url.params))
        return httpx.Response(200, json=[HOLD] if len(calls) == 1 else [])

    with client(respond) as sdk:
        assert sdk.list_refund_holds(admin_token="admin", limit=1) == [
            RefundHold("operation-1", "other-agent", "fixture", "ORDER-1024", Decimal("50.25"),
                       "decision-1", datetime(2026, 12, 1, 18, tzinfo=timezone.utc)),
        ]
        assert sdk.list_refund_holds(admin_token="admin", offset=1) == []
    assert calls == [
        {"organization_id": "org", "limit": "1", "offset": "0"},
        {"organization_id": "org", "limit": "50", "offset": "1"},
    ]


def test_agent_filter_applies_to_each_page():
    def respond(request):
        assert request.headers["Authorization"] == "Bearer admin"
        params = dict(request.url.params)
        offset = params.pop("offset")
        assert params == {"organization_id": "org", "agent_id": "other-agent", "limit": "1"}
        return httpx.Response(200, json=[HOLD] if offset == "0" else [])

    with client(respond) as sdk:
        options = dict(admin_token="admin", agent_id="other-agent", limit=1)
        assert sdk.list_refund_holds(**options)[0].agent_id == "other-agent"
        assert sdk.list_refund_holds(**options, offset=1) == []


def test_mixed_agent_page_is_rejected_without_retry():
    calls = []

    def respond(request):
        calls.append(request.url.params.get("agent_id"))
        return httpx.Response(200, json=[HOLD, {**HOLD, "operation_id": "two", "agent_id": "agent"}])

    with client(respond) as sdk, pytest.raises(VerityGridError, match="^Invalid refund hold page$"):
        sdk.list_refund_holds(admin_token="admin", agent_id="other-agent")
    assert calls == ["other-agent"]


@pytest.mark.parametrize("change", [
    {"amount": 1.5}, {"amount": "0.00"}, {"amount": "NaN"}, {"amount": "1.001"},
    {"agent_id": " "}, {"adapter_id": None}, {"decision_id": []}, {"order_id": "other"},
    {"reserved_at": "invalid"}, {"reserved_at": "2026-12-01T12:00:00"}, {"idempotency_key": "private"},
])
def test_bad_hold_rejects_whole_page_without_exposing_details(change):
    rows = [HOLD, {**HOLD, "operation_id": "operation-2", **change}]
    with client(lambda _: httpx.Response(200, json=rows)) as sdk:
        with pytest.raises(VerityGridError, match="^Invalid refund hold$"):
            sdk.list_refund_holds(admin_token="admin")


@pytest.mark.parametrize("rows,limit", [({}, 1), ([HOLD, HOLD], 2), ([HOLD, {**HOLD, "operation_id": "two"}], 1)])
def test_invalid_hold_pages(rows, limit):
    with client(lambda _: httpx.Response(200, json=rows)) as sdk:
        with pytest.raises(VerityGridError, match="^Invalid refund hold page$"):
            sdk.list_refund_holds(admin_token="admin", limit=limit)


@pytest.mark.parametrize("options", [
    {"admin_token": ""}, {"limit": False}, {"limit": 101}, {"offset": -1},
    {"agent_id": ""}, {"agent_id": " "}, {"agent_id": False}, {"agent_id": "x" * 37},
])
def test_invalid_request_is_not_dispatched(options):
    with client(lambda _: pytest.fail("Unexpected request")) as sdk, pytest.raises(ValueError):
        sdk.list_refund_holds(**{"admin_token": "admin", **options})


def test_denial_never_retries_with_agent_key():
    calls = []

    def denied(request):
        calls.append(request.headers["Authorization"])
        return httpx.Response(401, json={"detail": "private"})

    with client(denied) as sdk, pytest.raises(VerityGridError) as error:
        sdk.list_refund_holds(admin_token="reviewer")
    assert error.value.status_code == 401 and "private" not in str(error.value)
    assert calls == ["Bearer reviewer"]
