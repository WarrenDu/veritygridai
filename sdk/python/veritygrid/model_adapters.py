"""Translate completed model tool calls to protected synthetic refund requests."""

import json
from dataclasses import dataclass
from typing import Any, Literal

from . import Result, VerityGrid


Provider = Literal["openai", "anthropic", "ollama"]

_TOOLS = {
    "verify_refund": "Check synthetic refund policy without executing or opening an approval.",
    "execute_refund": "Submit a synthetic refund for enforcement. Only SUCCEEDED confirms a refund.",
}


def _parameters() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "order_id": {"type": "string", "description": "Order identifier, e.g. ORDER-1024."},
            "amount": {"type": "string", "description": "Positive decimal string, e.g. 50.00."},
        },
        "required": ["order_id", "amount"],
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
    result: Result
    output: dict[str, str]


class ModelAdapter:
    """Bind a provider's tool format to a host-configured VerityGrid client."""

    def __init__(self, client: VerityGrid, provider: Provider) -> None:
        if provider not in ("openai", "anthropic", "ollama"):
            raise ValueError("Unsupported model provider")
        self._client = client
        self._provider = provider

    def tools(self) -> list[dict[str, Any]]:
        """Return fresh tool definitions for the provider's tools parameter."""
        tools = []
        for name, description in _TOOLS.items():
            tool = {"name": name, "description": description}
            if self._provider == "openai":
                tools.append({"type": "function", **tool, "parameters": _parameters(), "strict": True})
            elif self._provider == "anthropic":
                tools.append({**tool, "input_schema": _parameters()})
            else:
                tools.append({"type": "function", "function": {**tool, "parameters": _parameters()}})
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

        if not isinstance(name, str) or name not in _TOOLS:
            raise ValueError("Unsupported refund tool")
        if not isinstance(arguments, dict) or set(arguments) != {"order_id", "amount"}:
            raise ValueError("Expected exactly order_id and amount")
        parameters = {key: _required_string(value, key) for key, value in arguments.items()}
        return name, parameters, reference

    def handle(
        self,
        call: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        approval_id: str | None = None,
    ) -> ToolReply:
        """Handle one complete call. The host supplies execution keys and approved IDs."""
        name, parameters, reference = self._parse(call)
        if name == "verify_refund":
            result = self._client.verify(tool="issue_refund", parameters=parameters)
        else:
            result = self._client.execute(
                tool="issue_refund",
                parameters=parameters,
                idempotency_key=_required_string(idempotency_key, "idempotency_key"),
                approval_id=approval_id,
            )

        # Keep approval references and raw downstream results in the host application.
        public_fields = ("decision", "reason_codes", "execution_status")
        content = json.dumps({key: result.data[key] for key in public_fields if key in result.data})
        if self._provider == "openai":
            output = {"type": "function_call_output", "call_id": reference, "output": content}
        elif self._provider == "anthropic":
            output = {"type": "tool_result", "tool_use_id": reference, "content": content}
        else:
            output = {"role": "tool", "tool_name": reference, "content": content}
        return ToolReply(result, output)
