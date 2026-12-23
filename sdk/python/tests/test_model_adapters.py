import json

import httpx
import pytest

from veritygrid import SimulationResult, VerityGrid, VerityGridError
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
@pytest.mark.parametrize("name,tool,parameters,effect,decision", [
    ("simulate_refund", "issue_refund", PARAMETERS, "financial", "REQUIRE_APPROVAL"),
    ("simulate_order_status", "get_order_status", {"order_id": "ORDER-1024"}, "read_only", "ALLOW"),
])
def test_simulation_only_adapter(provider, name, tool, parameters, effect, decision):
    requests = []

    def simulate(request):
        requests.append(request.url.path)
        assert json.loads(request.content) == {
            "organization_id": "org", "agent_id": "agent", "session_id": "session",
            "tool_name": tool, "parameters": parameters,
        }
        return httpx.Response(200, json={
            "mode": "SIMULATION", "decision": decision, "reason_codes": ["POLICY_CHECK"],
            "explanation": "Host only", "policy_version": "private", "tool_version": "1", "side_effect": effect,
        })

    with client(simulate) as sdk:
        adapter = ModelAdapter(sdk, provider, allowed_tools=(name,))
        definition, = adapter.tools()
        if provider == "ollama":
            definition = definition["function"]
        assert definition["name"] == name
        schema = definition["input_schema" if provider == "anthropic" else "parameters"]
        assert set(schema["required"]) == set(schema["properties"]) == set(parameters)
        assert schema["additionalProperties"] is False
        call = tool_call(provider, name, parameters)
        with pytest.raises(ValueError):
            ModelAdapter(sdk, provider).handle(call)
        for action in ("get_order_status", "execute_refund", "verify_refund"):
            with pytest.raises(ValueError, match="Unsupported model tool"):
                adapter.handle(tool_call(provider, action), idempotency_key="host-key")
        for field in ("approval_id", "tool_version", "idempotency_key"):
            with pytest.raises(ValueError):
                adapter.handle(tool_call(provider, name, {**parameters, field: "1"}))
        with pytest.raises(ValueError):
            adapter.handle(call, approval_id="private")
        with pytest.raises(ValueError):
            adapter.handle(call, idempotency_key="key")
        reply = adapter.handle(call)
        assert requests == ["/api/v1/simulate"]
        assert isinstance(reply.result, SimulationResult)
        assert reply.result.policy_version == "private"
        assert json.loads(reply.output["output" if provider == "openai" else "content"]) == {
            "mode": "SIMULATION", "decision": decision, "reason_codes": ["POLICY_CHECK"],
        }


def test_simulation_contract_mismatch_never_falls_back_to_execution():
    paths = []

    def mismatch(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={
            "mode": "SIMULATION", "decision": "ALLOW", "reason_codes": ["POLICY_ALLOW"],
            "explanation": "Allowed", "policy_version": "v1", "tool_version": "1", "side_effect": "read_only",
        })

    with client(mismatch) as sdk:
        adapter = ModelAdapter(sdk, "openai", allowed_tools=("simulate_refund", "execute_refund"))
        with pytest.raises(VerityGridError, match="Unexpected tool contract"):
            adapter.handle(tool_call("openai", "simulate_refund"))
    assert paths == ["/api/v1/simulate"]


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


@pytest.mark.parametrize("provider", PROVIDERS)
def test_read_only_adapter_rechecks_each_call_and_limits_model_output(provider):
    requests = []
    execution_id = "315b47f6-1305-4451-8c17-784d11f8b461"

    def execute(request):
        assert request.url.path == "/api/v1/execute"
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(200, json={
                "decision": "ALLOW", "execution_status": "SUCCEEDED", "execution_id": execution_id,
                "execution": {"status": "SUCCEEDED", "order_status": "shipped"},
            })
        return httpx.Response(200, json={
            "decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["UNAUTHORIZED_RESOURCE"],
        })

    with client(execute) as sdk:
        adapter = ModelAdapter(sdk, provider, allowed_tools=("get_order_status",))
        definition, = adapter.tools()
        if provider == "ollama":
            definition = definition["function"]
        assert definition["name"] == "get_order_status"
        schema = definition["input_schema" if provider == "anthropic" else "parameters"]
        assert schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"]) == ["order_id"]
        assert schema["properties"]["order_id"]["pattern"] == "^ORDER-[0-9]{1,12}$"
        call = tool_call(provider, "get_order_status", {"order_id": "ORDER-1024"})
        reply = adapter.handle(call, idempotency_key="host-key")
        assert reply.result.execution_id == execution_id
        content = json.dumps({"decision": "ALLOW", "execution_status": "SUCCEEDED", "order_status": "shipped"})
        assert reply.output == {
            "openai": {"type": "function_call_output", "call_id": "call-1", "output": content},
            "anthropic": {"type": "tool_result", "tool_use_id": "call-1", "content": content},
            "ollama": {"role": "tool", "tool_name": "get_order_status", "content": content},
        }[provider]
        retry = adapter.handle(call, idempotency_key="host-key")
        assert json.loads(retry.output["output" if provider == "openai" else "content"]) == {
            "decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["UNAUTHORIZED_RESOURCE"],
        }
    assert requests == [{
        "organization_id": "org", "agent_id": "agent", "session_id": "session",
        "credential": "fixture-agent-key", "tool_name": "get_order_status",
        "parameters": {"order_id": "ORDER-1024"}, "idempotency_key": "host-key", "approval_id": None,
    }] * 2


@pytest.mark.parametrize("provider", PROVIDERS)
def test_reviewed_read_keeps_review_in_host_and_returns_one_status(provider):
    requests = []
    execution_id = "315b47f6-1305-4451-8c17-784d11f8b461"

    def execute(request):
        assert request.url.path == "/api/v1/execute"
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(200, json={
                "decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED", "approval_id": "private-review",
            })
        if len(requests) == 2:
            return httpx.Response(200, json={
                "decision": "ALLOW", "execution_status": "SUCCEEDED", "execution_id": execution_id,
                "execution": {"status": "SUCCEEDED", "order_status": "processing"},
            })
        return httpx.Response(200, json={
            "decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["INVALID_APPROVAL"],
        })

    with client(execute) as sdk:
        adapter = ModelAdapter(sdk, provider, allowed_tools=("get_order_status",))
        call = tool_call(provider, "get_order_status", {"order_id": "ORDER-1024"})
        pending = adapter.handle_reviewed_read(call, idempotency_key="host-key")
        assert pending.result.approval_id == "private-review"
        field = "output" if provider == "openai" else "content"
        assert json.loads(pending.output[field]) == {"decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED"}
        assert len(requests) == 1
        resume = {"idempotency_key": "host-key", "approval_id": pending.result.approval_id}
        approved = adapter.handle_reviewed_read(call, **resume)
        assert approved.result.execution_id == execution_id
        content = json.dumps({"decision": "ALLOW", "execution_status": "SUCCEEDED", "order_status": "processing"})
        assert approved.output == {
            "openai": {"type": "function_call_output", "call_id": "call-1", "output": content},
            "anthropic": {"type": "tool_result", "tool_use_id": "call-1", "content": content},
            "ollama": {"role": "tool", "tool_name": "get_order_status", "content": content},
        }[provider]
        replay = adapter.handle_reviewed_read(call, **resume)
        assert json.loads(replay.output[field]) == {
            "decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["INVALID_APPROVAL"],
        }
    common = {
        "organization_id": "org", "agent_id": "agent", "session_id": "session",
        "credential": "fixture-agent-key", "tool_name": "get_order_status",
        "parameters": {"order_id": "ORDER-1024"}, "idempotency_key": "host-key",
    }
    assert requests == [{**common, "request_read_approval": True}] + [{**common, "approval_id": "private-review"}] * 2


@pytest.mark.parametrize("provider", PROVIDERS)
def test_reviewed_read_requires_host_context_and_enabled_read(provider):
    with client(lambda _: pytest.fail("Unexpected gateway request")) as sdk:
        args = {"order_id": "ORDER-1024"}
        call = tool_call(provider, "get_order_status", args)
        with pytest.raises(ValueError):
            ModelAdapter(sdk, provider).handle_reviewed_read(call, idempotency_key="host-key")
        adapter = ModelAdapter(sdk, provider, allowed_tools=("get_order_status", "execute_refund"))
        with pytest.raises(ValueError):
            adapter.handle_reviewed_read(tool_call(provider, "execute_refund"), idempotency_key="host-key")
        for field in ("approval_id", "idempotency_key", "request_read_approval", "credential", "session_id"):
            invalid = tool_call(provider, "get_order_status", {**args, field: "model"})
            with pytest.raises(ValueError):
                adapter.handle_reviewed_read(invalid, idempotency_key="host-key")
        with pytest.raises(ValueError):
            adapter.handle_reviewed_read(call, idempotency_key=" ")
        with pytest.raises(ValueError):
            adapter.handle_reviewed_read(call, idempotency_key="host-key", approval_id=" ")


@pytest.mark.parametrize("provider", PROVIDERS)
def test_model_tool_selection_and_read_inputs_are_enforced_before_dispatch(provider):
    with client(lambda _: pytest.fail("Unexpected gateway request")) as sdk:
        args = {"order_id": "ORDER-1024"}
        call = tool_call(provider, "get_order_status", args)
        with pytest.raises(ValueError):
            ModelAdapter(sdk, provider, allowed_tools=("unknown",))
        with pytest.raises(ValueError):
            ModelAdapter(sdk, provider).handle(call, idempotency_key="host-key")
        reader = ModelAdapter(sdk, provider, allowed_tools=("get_order_status",))
        for name in ("verify_refund", "execute_refund"):
            with pytest.raises(ValueError):
                reader.handle(tool_call(provider, name), idempotency_key="host-key")
        with pytest.raises(ValueError):
            reader.handle(call)
        with pytest.raises(ValueError):
            reader.handle(call, idempotency_key="host-key", approval_id="approved")
        for field in ("amount", "idempotency_key", "credential", "approval_id", "tool_version", "agent_id"):
            with pytest.raises(ValueError):
                reader.handle(tool_call(provider, "get_order_status", {**args, field: "model"}),
                              idempotency_key="host-key")
        for invalid in ({}, {"order_id": 123}, {"order_id": "other"}):
            with pytest.raises(ValueError):
                reader.handle(tool_call(provider, "get_order_status", invalid), idempotency_key="host-key")


def test_review_denial_and_ambiguous_lookup_never_trigger_an_ordinary_read():
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if body.get("request_read_approval"):
            return httpx.Response(200, json={
                "decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["READ_APPROVAL_NOT_REQUIRED"],
            })
        raise httpx.ReadTimeout("timeout")

    with client(respond) as sdk:
        adapter = ModelAdapter(sdk, "openai", allowed_tools=("get_order_status",))
        call = tool_call("openai", "get_order_status", {"order_id": "ORDER-1024"})
        blocked = adapter.handle_reviewed_read(call, idempotency_key="first")
        assert json.loads(blocked.output["output"]) == {
            "decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["READ_APPROVAL_NOT_REQUIRED"],
        }
        with pytest.raises(VerityGridError, match="Could not confirm"):
            adapter.handle_reviewed_read(call, idempotency_key="second", approval_id="approved")
    assert len(requests) == 2 and requests[1]["approval_id"] == "approved"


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
