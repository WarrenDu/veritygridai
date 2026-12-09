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
from veritygrid import VerityGrid
from veritygrid.mcp_gateway import create_server


def test_mcp_gateway_is_discoverable_over_stdio():
    config = StdioServerParameters(
        command=sys.executable,
        args=["-m", "veritygrid.mcp_gateway"],
        env={
            "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
            "VERITYGRID_AGENT_KEY": "fixture-credential",
            "VERITYGRID_ORGANIZATION_ID": "org",
            "VERITYGRID_AGENT_ID": "agent",
            "VERITYGRID_SESSION_ID": "session",
        },
    )

    async def discover():
        async with asyncio.timeout(10):
            async with stdio_client(config) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                result = await session.list_tools()
                assert {tool.name for tool in result.tools} == {"verify_refund", "execute_refund"}

    asyncio.run(discover())


def test_mcp_tools_forward_refunds_through_the_bound_gateway_identity():
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == "/api/v1/verify":
            return httpx.Response(200, json={"decision": "REQUIRE_APPROVAL", "reason_codes": ["AMOUNT_THRESHOLD"]})
        return httpx.Response(200, json={
            "decision": "ALLOW", "execution_status": "SUCCEEDED", "execution_id": "recorded-execution",
        })

    async def exercise_tools(server):
        tools = {tool.name: tool for tool in await server.list_tools()}
        assert set(tools) == {"verify_refund", "execute_refund"}
        for tool in tools.values():
            assert not {"credential", "agent_id", "organization_id", "session_id"} & tool.inputSchema["properties"].keys()
        arguments = {"order_id": "ORDER-1024", "amount": "150.00"}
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
        asyncio.run(exercise_tools(create_server(client)))

    verify, execute = requests
    common = {
        "organization_id": "org", "agent_id": "agent", "session_id": "session",
        "tool_name": "issue_refund", "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
    }
    assert verify.url.path == "/api/v1/verify"
    assert verify.headers["Authorization"] == "Bearer fixture-credential"
    assert json.loads(verify.content) == common
    assert execute.url.path == "/api/v1/execute"
    assert json.loads(execute.content) == {
        **common, "credential": "fixture-credential", "idempotency_key": "exact-action", "approval_id": "approved-id",
    }
