import asyncio
import json
import os
import sys
from importlib.util import find_spec

import httpx
import pytest

if find_spec("mcp") is None:
    pytest.skip("Install the SDK's MCP extra to run these tests", allow_module_level=True)

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError
from veritygrid import VerityGrid
from veritygrid.mcp_gateway import create_server, main


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("simulation_only", [False, True])
def test_mcp_gateway_is_discoverable_over_stdio(enabled, simulation_only):
    config = StdioServerParameters(
        command=sys.executable,
        args=["-m", "veritygrid.mcp_gateway"],
        env={
            "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
            "VERITYGRID_AGENT_KEY": "fixture-credential",
            "VERITYGRID_ORGANIZATION_ID": "org",
            "VERITYGRID_AGENT_ID": "agent",
            "VERITYGRID_SESSION_ID": "session",
            "VERITYGRID_MCP_READ_REVIEWS": "1" if enabled else "0",
            "VERITYGRID_MCP_SIMULATION_ONLY": "1" if simulation_only else "0",
        },
    )

    async def discover():
        async with asyncio.timeout(10):
            async with stdio_client(config) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                result = await session.list_tools()
                tools = {tool.name: tool for tool in result.tools}
                if simulation_only:
                    assert set(tools) == {"simulate_order_status", "simulate_refund"}
                    for tool in tools.values():
                        assert tool.outputSchema["properties"]["mode"]["const"] == "SIMULATION"
                    return
                read = tools["get_order_status"]
                assert set(read.inputSchema["properties"]) == {"order_id", "idempotency_key", "tool_version"}
                assert set(read.inputSchema["required"]) == {"order_id", "idempotency_key"}
                assert read.inputSchema["properties"]["tool_version"]["const"] == "1"
                assert "order_status" in read.outputSchema["properties"]
                for name in ("request_order_status_approval", "get_reviewed_order_status"):
                    assert (name in tools) == enabled
                    if enabled:
                        assert tools[name].inputSchema["properties"] == read.inputSchema["properties"]
                        assert set(tools[name].outputSchema["properties"]) == {
                            "decision", "execution_status", "reason_codes", "order_status",
                        }
                assert set(tools["simulate_order_status"].inputSchema["properties"]) == {"order_id", "tool_version"}
                simulation = tools["simulate_refund"]
                assert simulation.inputSchema["properties"]["tool_version"]["const"] == "1"
                assert simulation.outputSchema["properties"]["mode"]["const"] == "SIMULATION"

    asyncio.run(discover())


@pytest.mark.parametrize("value", ["", "true", " 1", "2"])
def test_invalid_simulation_setting_stops_startup(monkeypatch, value):
    for field in ("AGENT_KEY", "ORGANIZATION_ID", "AGENT_ID", "SESSION_ID"):
        monkeypatch.setenv(f"VERITYGRID_{field}", "fixture")
    monkeypatch.setenv("VERITYGRID_MCP_SIMULATION_ONLY", value)
    with pytest.raises(SystemExit, match="VERITYGRID_MCP_SIMULATION_ONLY must be 0 or 1"):
        main()


def test_mcp_review_is_private_bound_and_single_use():
    calls = []
    args = {"order_id": "ORDER-1024", "idempotency_key": "read-key"}

    def respond(request):
        assert request.url.path == "/api/v1/execute"
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(200, json={
                "decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED", "approval_id": "private-review",
            })
        if len(calls) == 2:
            return httpx.Response(200, json={
                "decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["INVALID_APPROVAL"],
            })
        return httpx.Response(200, json={
            "decision": "ALLOW", "execution_status": "SUCCEEDED",
            "execution_id": "315b47f6-1305-4451-8c17-784d11f8b461",
            "execution": {"status": "SUCCEEDED", "order_status": "shipped"},
        })

    async def exercise(server, other):
        request, resume = "request_order_status_approval", "get_reviewed_order_status"
        for tool in (request, resume):
            for invalid in ({"order_id": "other"}, {"tool_version": "2"}, {"idempotency_key": " "}):
                with pytest.raises(ToolError):
                    await server.call_tool(tool, {**args, **invalid})
        assert not calls
        pending = await server.call_tool(request, args)
        assert pending[1]["decision"] == "REQUIRE_APPROVAL"
        assert "private-review" not in str(pending) and "fixture-credential" not in str(pending)
        for target, change in ((other, {}), (server, {"order_id": "ORDER-2000"}),
                               (server, {"idempotency_key": "wrong"})):
            _, blocked = await target.call_tool(resume, {**args, **change})
            assert blocked["reason_codes"] == ["READ_REVIEW_NOT_FOUND"]
        assert len(calls) == 1
        _, early = await server.call_tool(resume, args)
        assert early["reason_codes"] == ["INVALID_APPROVAL"] and early.get("order_status") is None
        approved = await server.call_tool(resume, args)
        assert approved[1]["order_status"] == "shipped"
        assert "private-review" not in str(approved) and "execution_id" not in str(approved)
        _, replay = await server.call_tool(resume, args)
        assert replay["reason_codes"] == ["READ_REVIEW_NOT_FOUND"]

    with VerityGrid(
        "fixture-credential", organization_id="org", agent_id="agent", session_id="session",
        transport=httpx.MockTransport(respond),
    ) as client:
        asyncio.run(exercise(create_server(client, enable_read_reviews=True),
                             create_server(client, enable_read_reviews=True)))
    common = {
        "organization_id": "org", "agent_id": "agent", "session_id": "session",
        "credential": "fixture-credential", "tool_name": "get_order_status",
        "parameters": {"order_id": "ORDER-1024"}, "idempotency_key": "read-key",
    }
    assert calls == [{**common, "request_read_approval": True}] + [{**common, "approval_id": "private-review"}] * 2


def test_mcp_review_expiry_and_errors_do_not_fall_back(monkeypatch):
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(200, json={
                "decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["READ_APPROVAL_NOT_REQUIRED"],
            })
        if len(calls) == 2:
            return httpx.Response(200, json={
                "decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED", "approval_id": "private-review",
            })
        raise httpx.ReadTimeout("private-review")

    async def exercise(server):
        args = {"order_id": "ORDER-1024", "idempotency_key": "review"}
        monkeypatch.setattr("veritygrid.mcp_gateway.monotonic", lambda: 10)
        _, denied = await server.call_tool("request_order_status_approval", args)
        assert denied["reason_codes"] == ["READ_APPROVAL_NOT_REQUIRED"]
        await server.call_tool("request_order_status_approval", args)
        with pytest.raises(ToolError) as error:
            await server.call_tool("get_reviewed_order_status", args)
        assert "private-review" not in str(error.value)
        monkeypatch.setattr("veritygrid.mcp_gateway.monotonic", lambda: 910)
        _, expired = await server.call_tool("get_reviewed_order_status", args)
        assert expired["reason_codes"] == ["READ_REVIEW_NOT_FOUND"]
        assert len(calls) == 3

    with VerityGrid(
        "fixture-credential", organization_id="org", agent_id="agent", session_id="session",
        transport=httpx.MockTransport(respond),
    ) as client:
        asyncio.run(exercise(create_server(client, enable_read_reviews=True)))


def test_mcp_review_cache_evicts_oldest_without_looking_up_order(monkeypatch):
    monkeypatch.setattr("veritygrid.mcp_gateway._MAX_READ_REVIEWS", 2)

    def respond(request):
        body = json.loads(request.content)
        assert body["request_read_approval"] is True
        return httpx.Response(200, json={
            "decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED", "approval_id": "private-review",
        })

    async def exercise(server):
        for key in ("first", "second", "third"):
            await server.call_tool("request_order_status_approval", {"order_id": "ORDER-1", "idempotency_key": key})
        _, result = await server.call_tool("get_reviewed_order_status", {
            "order_id": "ORDER-1", "idempotency_key": "first",
        })
        assert result["reason_codes"] == ["READ_REVIEW_NOT_FOUND"]

    with VerityGrid(
        "fixture-credential", organization_id="org", agent_id="agent", session_id="session",
        transport=httpx.MockTransport(respond),
    ) as client:
        asyncio.run(exercise(create_server(client, enable_read_reviews=True)))


def test_mcp_simulation_validates_inputs_and_sanitizes_gateway_errors():
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(401, text="private gateway detail")

    async def exercise(server):
        args = {"order_id": "ORDER-1024", "amount": "5.00"}
        for invalid in ({"tool_version": "2"}, {"order_id": "other"}, {"amount": "1e2"}):
            with pytest.raises(ToolError):
                await server.call_tool("simulate_refund", {**args, **invalid})
        assert not calls
        with pytest.raises(ToolError) as error:
            await server.call_tool("simulate_refund", args)
        assert "private gateway detail" not in str(error.value)
        assert "fixture-credential" not in str(error.value)
        assert len(calls) == 1 and calls[0].url.path == "/api/v1/simulate"

    with VerityGrid(
        "fixture-credential", organization_id="org", agent_id="agent", session_id="session",
        transport=httpx.MockTransport(respond),
    ) as client:
        asyncio.run(exercise(create_server(client)))


def test_refund_tools_reject_simulation_responses_without_retry():
    paths = []

    def respond(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={
            "mode": "SIMULATION", "decision": "ALLOW", "reason_codes": ["POLICY_ALLOW"],
            "explanation": "private response", "policy_version": "v1", "tool_version": "1",
            "side_effect": "financial",
        })

    async def exercise(server):
        args = {"order_id": "ORDER-1024", "amount": "5.00"}
        for name, extra in (("verify_refund", {}), ("execute_refund", {"idempotency_key": "once"})):
            with pytest.raises(ToolError) as error:
                await server.call_tool(name, {**args, **extra})
            assert "private response" not in str(error.value)

    with VerityGrid("fixture-credential", organization_id="org", agent_id="agent", session_id="session",
                    transport=httpx.MockTransport(respond)) as client:
        asyncio.run(exercise(create_server(client)))
    assert paths == ["/api/v1/verify", "/api/v1/execute"]


def test_mcp_order_retry_rechecks_access_with_bound_identity():
    calls = []

    def respond(request):
        assert request.url.path == "/api/v1/execute"
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(200, json={
                "decision": "ALLOW", "execution_status": "SUCCEEDED",
                "execution_id": "315b47f6-1305-4451-8c17-784d11f8b461",
                "execution": {"status": "SUCCEEDED", "order_status": "processing"},
            })
        return httpx.Response(200, json={
            "decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["READ_APPROVAL_UNAVAILABLE"],
        })

    async def exercise(server):
        args = {"order_id": "ORDER-1024", "idempotency_key": "read-key"}
        for invalid in ({"tool_version": "2"}, {"order_id": "other"}, {"idempotency_key": " "}):
            with pytest.raises(ToolError):
                await server.call_tool("get_order_status", {**args, **invalid})
        assert not calls
        _, result = await server.call_tool("get_order_status", args)
        assert result["order_status"] == "processing"
        _, retry = await server.call_tool("get_order_status", args)
        assert retry["decision"] == "BLOCK" and retry["reason_codes"] == ["READ_APPROVAL_UNAVAILABLE"]
        assert retry.get("order_status") is None and retry.get("execution_id") is None

    with VerityGrid(
        "fixture-credential", organization_id="org", agent_id="agent", session_id="session",
        transport=httpx.MockTransport(respond),
    ) as client:
        asyncio.run(exercise(create_server(client)))
    assert calls == [{
        "organization_id": "org", "agent_id": "agent", "session_id": "session",
        "credential": "fixture-credential", "tool_name": "get_order_status",
        "parameters": {"order_id": "ORDER-1024"}, "idempotency_key": "read-key", "approval_id": None,
    }] * 2


@pytest.mark.parametrize("simulation_only", [False, True])
def test_mcp_tools_forward_refunds_through_the_bound_gateway_identity(simulation_only):
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == "/api/v1/simulate":
            if json.loads(request.content)["tool_name"] == "get_order_status":
                return httpx.Response(200, json={
                    "mode": "SIMULATION", "decision": "ALLOW", "reason_codes": ["POLICY_ALLOW"],
                    "explanation": "Permitted", "policy_version": "v3", "tool_version": "1",
                    "side_effect": "read_only",
                })
            return httpx.Response(200, json={
                "mode": "SIMULATION", "decision": "REQUIRE_APPROVAL", "reason_codes": ["HUMAN_APPROVAL_REQUIRED"],
                "explanation": "Review required", "policy_version": "v3", "tool_version": "1",
                "side_effect": "financial",
            })
        if request.url.path == "/api/v1/verify":
            return httpx.Response(200, json={"decision": "REQUIRE_APPROVAL", "reason_codes": ["AMOUNT_THRESHOLD"]})
        return httpx.Response(200, json={
            "decision": "ALLOW", "execution_status": "SUCCEEDED", "execution_id": "recorded-execution",
        })

    async def exercise_tools(server):
        tools = {tool.name: tool for tool in await server.list_tools()}
        expected = {"simulate_order_status", "simulate_refund"}
        if not simulation_only:
            expected.update(("get_order_status", "verify_refund", "execute_refund"))
        assert set(tools) == expected
        for tool in tools.values():
            assert not {"credential", "agent_id", "organization_id", "session_id"} & tool.inputSchema["properties"].keys()
        arguments = {"order_id": "ORDER-1024", "amount": "150.00"}
        _, read = await server.call_tool("simulate_order_status", {"order_id": "ORDER-1024"})
        assert read["side_effect"] == "read_only" and read["decision"] == "ALLOW"
        _, simulation = await server.call_tool("simulate_refund", arguments)
        assert simulation["mode"] == "SIMULATION" and simulation["tool_version"] == "1"
        assert simulation["decision"] == "REQUIRE_APPROVAL" and "approval_id" not in simulation
        if simulation_only:
            lookup = {"order_id": "ORDER-1024", "idempotency_key": "read-key"}
            for name, args in (
                ("get_order_status", lookup), ("request_order_status_approval", lookup),
                ("get_reviewed_order_status", lookup), ("verify_refund", arguments),
                ("execute_refund", {**arguments, "idempotency_key": "refund-key"}),
            ):
                with pytest.raises(ToolError, match="Unknown tool"):
                    await server.call_tool(name, args)
            return
        _, verification = await server.call_tool("verify_refund", arguments)
        assert verification["decision"] == "REQUIRE_APPROVAL"
        _, execution = await server.call_tool(
            "execute_refund", {**arguments, "idempotency_key": "exact-action", "approval_id": "approved-id"},
        )
        assert execution["execution_id"] == "recorded-execution"

    with VerityGrid(
        "fixture-credential", organization_id="org", agent_id="agent", session_id="session",
        transport=httpx.MockTransport(respond),
    ) as client:
        asyncio.run(exercise_tools(create_server(
            client, simulation_only=simulation_only, enable_read_reviews=simulation_only,
        )))

    read, simulate, *remaining = requests
    common = {
        "organization_id": "org", "agent_id": "agent", "session_id": "session",
        "tool_name": "issue_refund", "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
    }
    assert read.url.path == "/api/v1/simulate"
    assert read.headers["Authorization"] == "Bearer fixture-credential"
    assert json.loads(read.content) == {**common, "tool_name": "get_order_status", "parameters": {"order_id": "ORDER-1024"}}
    assert simulate.url.path == "/api/v1/simulate"
    assert simulate.headers["Authorization"] == "Bearer fixture-credential"
    assert json.loads(simulate.content) == common
    if simulation_only:
        assert not remaining
        return
    verify, execute = remaining
    assert verify.url.path == "/api/v1/verify"
    assert verify.headers["Authorization"] == "Bearer fixture-credential"
    assert json.loads(verify.content) == common
    assert execute.url.path == "/api/v1/execute"
    assert json.loads(execute.content) == {
        **common, "credential": "fixture-credential", "idempotency_key": "exact-action", "approval_id": "approved-id",
    }
