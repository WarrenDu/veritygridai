"""Translate completed model tool calls to protected synthetic gateway requests."""

import json
from dataclasses import dataclass
from typing import Any, Literal

from . import OrderStatusResult, Result, SimulationResult, VerityGrid


Provider = Literal["openai", "anthropic", "ollama"]
ToolName = Literal["verify_refund", "execute_refund", "get_order_status", "simulate_refund", "simulate_order_status"]
ToolResult = Result | OrderStatusResult | SimulationResult

_TOOLS = {
    "verify_refund": "Check synthetic refund policy without executing or opening an approval.",
    "execute_refund": "Submit a synthetic refund for enforcement. Only SUCCEEDED confirms a refund.",
    "get_order_status": "Read a synthetic order status. Only SUCCEEDED confirms the current status.",
    "simulate_refund": "Preview refund policy without issuing a refund or requesting approval.",
    "simulate_order_status": "Preview lookup policy without reading the order or requesting approval.",
}


def _parameters(name: str) -> dict[str, Any]:
    properties = {"order_id": {"type": "string", "description": "Order identifier, e.g. ORDER-1024."}}
    if name in ("get_order_status", "simulate_order_status"):
        properties["order_id"]["pattern"] = r"^ORDER-[0-9]{1,12}$"
    else:
        properties["amount"] = {"type": "string", "description": "Positive decimal string, e.g. 50.00."}
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _required_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected a nonempty string for {field}")
    return value


def _unique_arguments(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    arguments = dict(pairs)
    if len(arguments) != len(pairs):
        raise ValueError("Duplicate tool argument")
    return arguments


@dataclass(frozen=True)
class ToolReply:
    result: ToolResult
    output: dict[str, str]


class ModelAdapter:
    """Bind a provider's tool format to a host-configured VerityGrid client."""

    def __init__(
        self, client: VerityGrid, provider: Provider, *,
        allowed_tools: tuple[ToolName, ...] = ("verify_refund", "execute_refund"),
    ) -> None:
        if provider not in ("openai", "anthropic", "ollama"):
            raise ValueError("Unsupported model provider")
        self._allowed_tools = frozenset(allowed_tools)
        if not self._allowed_tools.issubset(_TOOLS):
            raise ValueError("Unsupported model tool")
        self._client = client
        self._provider = provider

    def tools(self) -> list[dict[str, Any]]:
        """Return fresh tool definitions for the provider's tools parameter."""
        tools = []
        for name, description in _TOOLS.items():
            if name not in self._allowed_tools:
                continue
            tool = {"name": name, "description": description}
            schema = _parameters(name)
            if self._provider == "openai":
                tools.append({"type": "function", **tool, "parameters": schema, "strict": True})
            elif self._provider == "anthropic":
                tools.append({**tool, "input_schema": schema})
            else:
                tools.append({"type": "function", "function": {**tool, "parameters": schema}})
        return tools

    def _parse(self, call: dict[str, Any]) -> tuple[str, dict[str, str], str]:
        if not isinstance(call, dict):
            raise ValueError("Expected a tool call object")
        if self._provider == "openai" and call.get("type") == "function_call":
            if call.get("status") not in (None, "completed"):
                raise ValueError("Expected a completed function call")
            reference = _required_string(call.get("call_id"), "call_id")
            name = call.get("name")
            raw = _required_string(call.get("arguments"), "arguments")
            try:
                arguments = json.loads(raw, object_pairs_hook=_unique_arguments)
            except (json.JSONDecodeError, RecursionError):
                raise ValueError("Invalid JSON tool arguments") from None
        elif self._provider == "anthropic" and call.get("type") == "tool_use":
            reference = _required_string(call.get("id"), "id")
            name, arguments = call.get("name"), call.get("input")
        elif self._provider == "ollama" and call.get("type", "function") == "function":
            function = call.get("function")
            if not isinstance(function, dict):
                raise ValueError("Expected an Ollama function object")
            name, arguments = function.get("name"), function.get("arguments")
            reference = name
        else:
            raise ValueError("Unexpected tool call type")

        if not isinstance(name, str) or name not in self._allowed_tools:
            raise ValueError("Unsupported model tool")
        if not isinstance(arguments, dict) or arguments.keys() != _parameters(name)["properties"].keys():
            raise ValueError("Unexpected tool arguments")
        parameters = {key: _required_string(value, key) for key, value in arguments.items()}
        return name, parameters, reference

    def handle_reviewed_read(
        self, call: dict[str, Any], *, idempotency_key: str, approval_id: str | None = None,
    ) -> ToolReply:
        """Request review, or resume the original order call with a host-held approval.

        While review is pending, keep the call open and retain the approval ID
        in the host. Send only the final tool reply to the provider.
        """
        name, parameters, reference = self._parse(call)
        if name != "get_order_status":
            raise ValueError("Only order status calls support read review")
        key = _required_string(idempotency_key, "idempotency_key")
        if approval_id is None:
            pending = self._client.request_order_status_approval(
                order_id=parameters["order_id"], idempotency_key=key,
            )
            return self._reply(reference, pending)
        result = self._client.get_order_status(
            order_id=parameters["order_id"], idempotency_key=key,
            approval_id=_required_string(approval_id, "approval_id"),
        )
        return self._reply(reference, result)

    def handle(
        self,
        call: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        approval_id: str | None = None,
    ) -> ToolReply:
        """Handle one complete call. The host supplies execution keys and approved IDs."""
        name, parameters, reference = self._parse(call)
        result: ToolResult
        if name in ("simulate_refund", "simulate_order_status"):
            if idempotency_key is not None or approval_id is not None:
                raise ValueError("Simulation does not accept execution keys or approvals")
            result = self._client.simulate(
                tool="issue_refund" if name == "simulate_refund" else "get_order_status",
                parameters=parameters,
            )
        elif name == "get_order_status":
            if approval_id is not None:
                raise ValueError("Use handle_reviewed_read for an approved order lookup")
            result = self._client.get_order_status(
                order_id=parameters["order_id"],
                idempotency_key=_required_string(idempotency_key, "idempotency_key"),
            )
        elif name == "verify_refund":
            result = self._client.verify(tool="issue_refund", parameters=parameters)
        elif name == "execute_refund":
            result = self._client.execute(
                tool="issue_refund",
                parameters=parameters,
                idempotency_key=_required_string(idempotency_key, "idempotency_key"),
                approval_id=approval_id,
            )
        else:
            raise ValueError("Unsupported model tool")
        return self._reply(reference, result)

    def _reply(self, reference: str, result: ToolResult) -> ToolReply:
        # Keep execution IDs, approvals and raw downstream results in the host.
        public: dict[str, Any]
        if isinstance(result, SimulationResult):
            public = {"mode": result.mode, "decision": result.decision, "reason_codes": result.reason_codes}
        elif isinstance(result, OrderStatusResult):
            public = {"decision": result.decision, "execution_status": result.execution_status}
            if result.order_status is not None:
                public["order_status"] = result.order_status
            else:
                public["reason_codes"] = result.reason_codes
        else:
            public_fields = ("decision", "reason_codes", "execution_status")
            public = {key: result.data[key] for key in public_fields if key in result.data}
        content = json.dumps(public)
        if self._provider == "openai":
            output = {"type": "function_call_output", "call_id": reference, "output": content}
        elif self._provider == "anthropic":
            output = {"type": "tool_result", "tool_use_id": reference, "content": content}
        else:
            output = {"role": "tool", "tool_name": reference, "content": content}
        return ToolReply(result, output)
