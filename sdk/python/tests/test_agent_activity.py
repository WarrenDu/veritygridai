from datetime import datetime, timezone

import httpx
import pytest

from veritygrid import AgentActivity, VerityGrid, VerityGridError


def client(handler):
    return VerityGrid(
        "private-agent-key", organization_id="org", agent_id="default", session_id="private-session",
        transport=httpx.MockTransport(handler),
    )


ROW = {
    "id": "decision-1", "kind": "verification", "created_at": "2026-12-01T11:00:00",
    "outcome": "REQUIRE_APPROVAL", "tool_name": "issue_refund",
}


def test_activity_pages_use_admin_only_and_preserve_default_agent():
    rows = [
        {**ROW, "id": "credential-1", "kind": "credential", "outcome": "agent_credential_rotated", "tool_name": None},
        {**ROW, "id": "execution-1", "kind": "execution", "outcome": "SUCCEEDED",
         "created_at": "2026-12-01T06:00:00-05:00"},
        {**ROW, "id": "approval-1", "kind": "approval", "outcome": "APPROVED"},
        ROW,
    ]
    calls = []

    def respond(request):
        assert request.method == "GET" and not request.content
        assert request.headers["Authorization"] == "Bearer operator"
        calls.append((request.url.path, dict(request.url.params)))
        offset = int(request.url.params["offset"])
        return httpx.Response(200, json=rows[offset:offset + 2] if "selected" in request.url.path else [])

    with client(respond) as sdk:
        first = sdk.agent_activity(admin_token="operator", agent_id="selected", limit=2)
        second = sdk.agent_activity(admin_token="operator", agent_id="selected", limit=2, offset=2)
        assert sdk.agent_activity(admin_token="operator") == []
    assert calls == [
        ("/api/v1/agents/selected/activity", {"organization_id": "org", "limit": "2", "offset": "0"}),
        ("/api/v1/agents/selected/activity", {"organization_id": "org", "limit": "2", "offset": "2"}),
        ("/api/v1/agents/default/activity", {"organization_id": "org", "limit": "50", "offset": "0"}),
    ]
    assert [item.kind for item in first + second] == ["credential", "execution", "approval", "verification"]
    assert first[0].tool_name is None
    assert first[1].created_at.tzinfo == timezone.utc
    assert first[1].created_at == second[1].created_at == datetime(2026, 12, 1, 11, tzinfo=timezone.utc)
    assert second[0] == AgentActivity("approval-1", "approval", first[1].created_at, "APPROVED", "issue_refund")


@pytest.mark.parametrize("filters", [
    {"kind": "verification"}, {"tool_name": "issue_refund"},
    {"kind": "verification", "tool_name": "issue_refund"},
])
def test_activity_filters_are_sent_with_each_page(filters):
    calls = []

    def respond(request):
        assert request.headers["Authorization"] == "Bearer operator"
        assert request.url.path == "/api/v1/agents/selected/activity"
        calls.append(dict(request.url.params))
        return httpx.Response(200, json=[ROW] if len(calls) == 1 else [])

    with client(respond) as sdk:
        options = dict(admin_token="operator", agent_id="selected", limit=1, **filters)
        assert sdk.agent_activity(**options)[0].id == ROW["id"]
        assert sdk.agent_activity(**options, offset=1) == []
    assert calls == [
        {"organization_id": "org", "limit": "1", "offset": str(offset), **filters} for offset in (0, 1)
    ]


@pytest.mark.parametrize("mismatch", [
    {"kind": "execution", "outcome": "SUCCEEDED"}, {"tool_name": "get_order_status"},
])
def test_mismatched_record_rejects_entire_filtered_page_without_retry(mismatch):
    calls = []

    def respond(request):
        calls.append(request.url)
        return httpx.Response(200, json=[ROW, {**ROW, "id": "other", **mismatch}])

    with client(respond) as sdk, pytest.raises(VerityGridError, match="does not match"):
        sdk.agent_activity(admin_token="operator", kind="verification", tool_name="issue_refund")
    assert len(calls) == 1


@pytest.mark.parametrize("options", [
    {"kind": "other"}, {"kind": []}, {"kind": ""}, {"tool_name": ""}, {"tool_name": 42},
    {"tool_name": "x" * 201},
    {"admin_token": ""}, {"agent_id": "../other"}, {"offset": -1}, {"offset": True}, {"limit": 0}, {"limit": 101},
])
def test_invalid_activity_request_stops_before_dispatch(options):
    with client(lambda _: pytest.fail("Unexpected request")) as sdk, pytest.raises(ValueError):
        sdk.agent_activity(**{"admin_token": "operator", **options})


@pytest.mark.parametrize("response", [
    {}, [ROW, None], [ROW, ROW], [ROW, {**ROW, "id": "2", "credential": "private"}],
    [{**ROW, "kind": "unknown"}], [{**ROW, "kind": "credential", "outcome": "agent_disabled"}],
    [{**ROW, "tool_name": None}], [{**ROW, "outcome": "APPROVED"}], [{**ROW, "created_at": "yesterday"}],
    [{**ROW, "id": ""}], [{**ROW, "id": "1"}, ROW, {**ROW, "id": "3"}],
])
def test_rejects_whole_invalid_page_without_exposing_payload(response):
    with client(lambda _: httpx.Response(200, json=response)) as sdk:
        with pytest.raises(VerityGridError, match="^Invalid agent activity( page)?$"):
            sdk.agent_activity(admin_token="operator", limit=2)


def test_rejected_operator_does_not_trigger_agent_retry():
    calls = []

    def denied(request):
        calls.append(request.headers["Authorization"])
        return httpx.Response(401, json={"detail": "private"})

    with client(denied) as sdk, pytest.raises(VerityGridError) as error:
        sdk.agent_activity(admin_token="reviewer")
    assert error.value.status_code == 401 and "private" not in str(error.value)
    assert calls == ["Bearer reviewer"]
