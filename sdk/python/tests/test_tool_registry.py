import httpx
import pytest

from veritygrid import RegisteredTool, ToolRegistry, VerityGrid, VerityGridError


REFUND = {
    "id": "r1", "name": "issue_refund", "tool_version": "1", "active": False,
    "supported": True, "permission": "issue_refund", "side_effect": "financial",
}
SNAPSHOT = {"organization_id": "org", "version": 4, "execution_paused": True, "tools": [REFUND]}


def client(handler, organization="org"):
    return VerityGrid("agent-key", organization_id=organization, agent_id="agent", session_id="session",
                      transport=httpx.MockTransport(handler))


def test_registry_uses_only_admin_and_preserves_unsupported_registrations():
    unknown = dict(REFUND, id="r2", name="get_order_status", tool_version="99",
                   active=True, supported=False, permission=None, side_effect=None)

    def respond(request):
        assert request.method == "GET" and not request.content
        assert request.url.raw_path == b"/api/v1/organizations/org%20test/tools"
        assert request.headers["Authorization"] == "Bearer admin"
        return httpx.Response(200, json=dict(SNAPSHOT, organization_id="org test", tools=[REFUND, unknown]))

    with client(respond, "org test") as sdk:
        assert sdk.organization_tools(admin_token="admin") == ToolRegistry(
            "org test", 4, True, (RegisteredTool(**REFUND), RegisteredTool(**unknown)),
        )


def test_empty_registry():
    with client(lambda _: httpx.Response(200, json=dict(SNAPSHOT, tools=[]))) as sdk:
        assert sdk.organization_tools(admin_token="admin").tools == ()


@pytest.mark.parametrize("change", [
    {"organization_id": "other"}, {"version": True}, {"version": 0}, {"execution_paused": 0},
    {"tools": {}}, {"tools": [None]}, {"tools": [REFUND, dict(REFUND, id="r2")]},
    {"tools": [REFUND, dict(REFUND, name="other", permission="other")]},
    {"tools": [dict(REFUND, active=1)]}, {"tools": [dict(REFUND, supported="false")]},
    {"tools": [dict(REFUND, tool_version=1)]}, {"tools": [dict(REFUND, id=" ")]},
    {"tools": [dict(REFUND, permission="other")]}, {"tools": [dict(REFUND, side_effect="unknown")]},
    {"tools": [dict(REFUND, supported=False)]}, {"tools": [dict(REFUND, adapter="private")]},
])
def test_invalid_registry_rejected_in_full(change):
    with client(lambda _: httpx.Response(200, json={**SNAPSHOT, **change})) as sdk:
        with pytest.raises(VerityGridError, match="^Invalid tool registry$"):
            sdk.organization_tools(admin_token="admin")


@pytest.mark.parametrize("org,token", [("org", " "), ("..", "admin"), ("a/b", "admin")])
def test_invalid_request_never_dispatched(org, token):
    with client(lambda _: pytest.fail("Unexpected request"), org) as sdk, pytest.raises(ValueError):
        sdk.organization_tools(admin_token=token)


def test_registry_denial_does_not_retry():
    calls = []

    def deny(request):
        calls.append(request.headers.get("Authorization"))
        return httpx.Response(401, json={"detail": "private"})

    with client(deny) as sdk, pytest.raises(VerityGridError) as error:
        sdk.organization_tools(admin_token="admin")
    assert error.value.status_code == 401
    assert calls == ["Bearer admin"]
