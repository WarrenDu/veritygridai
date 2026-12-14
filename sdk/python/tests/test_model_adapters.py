import json

import httpx
import pytest

from veritygrid import VerityGrid, VerityGridError
from veritygrid.model_adapters import ModelAdapter


PARAMETERS = {"order_id": "ORDER-1024", "amount": "150.00"}
PROVIDERS = ("openai", "anthropic", "ollama")


def client(handler):
    return VerityGrid(
        "fixture-agent-key", organization_id="org", agent_id="agent", session_id="session",
        transport=httpx.MockTransport(handler),
    )


def tool_call(provider, name, arguments=PARAMETERS):
    if provider == "openai":
        return {
            "type": "function_call", "id": "item-1", "call_id": "call-1",
            "name": name, "arguments": json.dumps(arguments),
        }
    if provider == "anthropic":
        return {"type": "tool_use", "id": "call-1", "name": name, "input": arguments}
    return {"function": {"index": 0, "name": name, "arguments": arguments}}


@pytest.mark.parametrize("provider", PROVIDERS)
def test_definitions_and_advisory_reply(provider):
    def verify(request):
        assert request.url.path == "/api/v1/verify"
        assert request.headers["Authorization"] == "Bearer fixture-agent-key"
        assert json.loads(request.content) == {
            "organization_id": "org", "agent_id": "agent", "session_id": "session",
            "tool_name": "issue_refund", "parameters": PARAMETERS,
        }
        return httpx.Response(200, json={"decision": "BLOCK", "reason_codes": ["EXPLICIT_TOOL_DENY"]})

    with client(verify) as sdk:
        adapter = ModelAdapter(sdk, provider)
        tools = adapter.tools()
        if provider in ("openai", "ollama"):
            assert all(tool["type"] == "function" for tool in tools)
        if provider == "ollama":
            tools = [tool["function"] for tool in tools]
        assert {tool["name"] for tool in tools} == {"verify_refund", "execute_refund"}
        for tool in tools:
            if provider == "openai":
                assert tool["strict"] is True
            schema = tool["input_schema" if provider == "anthropic" else "parameters"]
            assert schema["additionalProperties"] is False
            assert set(schema["properties"]) == set(schema["required"]) == set(PARAMETERS)
            assert all(field["type"] == "string" for field in schema["properties"].values())

        reply = adapter.handle(tool_call(provider, "verify_refund"))
        assert reply.result.decision == "BLOCK"
        content = json.dumps({"decision": "BLOCK", "reason_codes": ["EXPLICIT_TOOL_DENY"]})
        assert reply.output == {
            "openai": {"type": "function_call_output", "call_id": "call-1", "output": content},
            "anthropic": {"type": "tool_result", "tool_use_id": "call-1", "content": content},
            "ollama": {"role": "tool", "tool_name": "verify_refund", "content": content},
        }[provider]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_approval_retry_uses_host_context_and_keeps_private_fields_local(provider):
    requests = []

    def execute(request):
        assert request.url.path == "/api/v1/execute"
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(200, json={
                "decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED", "approval_id": "review-1",
            })
        return httpx.Response(200, json={
            "decision": "ALLOW", "execution_status": "SUCCEEDED", "execution": {"private": "detail"},
        })

    with client(execute) as sdk:
        adapter = ModelAdapter(sdk, provider)
        call = tool_call(provider, "execute_refund")
        pending = adapter.handle(call, idempotency_key="host-key")
        assert pending.result.approval_id == "review-1"
        field = "output" if provider == "openai" else "content"
        assert json.loads(pending.output[field]) == {"decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED"}
        done = adapter.handle(call, idempotency_key="host-key", approval_id=pending.result.approval_id)
        assert json.loads(done.output[field]) == {"decision": "ALLOW", "execution_status": "SUCCEEDED"}

    original = {
        "organization_id": "org", "agent_id": "agent", "session_id": "session",
        "credential": "fixture-agent-key", "tool_name": "issue_refund", "parameters": PARAMETERS,
        "idempotency_key": "host-key", "approval_id": None,
    }
    assert requests == [original, {**original, "approval_id": "review-1"}]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_reject_untrusted_arguments_before_dispatch(provider):
    with client(lambda _: pytest.fail("Unexpected gateway request")) as sdk:
        adapter = ModelAdapter(sdk, provider)
        for field in ("credential", "organization_id", "agent_id", "session_id", "approval_id", "idempotency_key"):
            call = tool_call(provider, "execute_refund", {**PARAMETERS, field: "model-value"})
            with pytest.raises(ValueError):
                adapter.handle(call, idempotency_key="host-key")
        for arguments in (None, [], {}, {"order_id": "ORDER-1024"}, {**PARAMETERS, "amount": 150}):
            with pytest.raises(ValueError):
                adapter.handle(tool_call(provider, "execute_refund", arguments), idempotency_key="host-key")
        with pytest.raises(ValueError):
            adapter.handle(tool_call(provider, "approve_refund"), idempotency_key="host-key")
        with pytest.raises(ValueError):
            adapter.handle(tool_call(provider, "execute_refund"))


def test_reject_incomplete_or_ambiguous_calls_before_dispatch():
    with client(lambda _: pytest.fail("Unexpected gateway request")) as sdk:
        with pytest.raises(ValueError):
            ModelAdapter(sdk, "unknown")
        openai = tool_call("openai", "execute_refund")
        anthropic = tool_call("anthropic", "execute_refund")
        duplicate = '{"order_id":"ORDER-1024","amount":"1","amount":"150"}'
        for provider, call in (
            ("openai", {**openai, "call_id": ""}),
            ("openai", {**openai, "status": "incomplete"}),
            ("openai", {**openai, "arguments": "{"}),
            ("openai", {**openai, "arguments": duplicate}),
            ("anthropic", {**anthropic, "id": None}),
            ("anthropic", openai),
            ("ollama", {"function": None}),
        ):
            with pytest.raises(ValueError):
                ModelAdapter(sdk, provider).handle(call, idempotency_key="host-key")


def test_ambiguous_execution_does_not_retry_or_claim_success():
    attempts = []

    def timeout(request):
        attempts.append(request)
        raise httpx.ReadTimeout("timeout")

    with client(timeout) as sdk:
        adapter = ModelAdapter(sdk, "openai")
        with pytest.raises(VerityGridError, match="Could not confirm"):
            adapter.handle(tool_call("openai", "execute_refund"), idempotency_key="host-key")
    assert len(attempts) == 1
