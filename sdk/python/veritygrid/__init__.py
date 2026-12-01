from dataclasses import dataclass
from typing import Any

import httpx


class VerityGridError(Exception):
    """The gateway call failed. Policy denials are returned as results."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class Result:
    decision: str
    execution_status: str | None
    approval_id: str | None
    data: dict[str, Any]


class VerityGrid:
    def __init__(
        self,
        api_key: str,
        *,
        organization_id: str,
        agent_id: str,
        session_id: str,
        base_url: str = "http://localhost:8000",
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._identity = {
            "organization_id": organization_id,
            "agent_id": agent_id,
            "session_id": session_id,
        }
        self._http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def __enter__(self) -> "VerityGrid":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def verify(self, *, tool: str, parameters: dict[str, Any]) -> Result:
        """Evaluate policy without dispatching a tool or requesting approval."""
        return self._post(
            "verify", tool, parameters,
            headers={"Authorization": f"Bearer {self._api_key}"},
        )

    def execute(
        self,
        *,
        tool: str,
        parameters: dict[str, Any],
        idempotency_key: str,
        approval_id: str | None = None,
    ) -> Result:
        """Submit an action. Retry ambiguous failures with the same action and key."""
        if not idempotency_key.strip():
            raise ValueError("idempotency_key is required")
        return self._post("execute", tool, parameters, fields={
            "credential": self._api_key,
            "idempotency_key": idempotency_key,
            "approval_id": approval_id,
        })

    def _post(
        self,
        endpoint: str,
        tool: str,
        parameters: dict[str, Any],
        *,
        fields: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Result:
        try:
            response = self._http.post(f"/api/v1/{endpoint}", headers=headers, json={
                **self._identity,
                "tool_name": tool,
                "parameters": parameters,
                **(fields or {}),
            })
        except httpx.TransportError:
            raise VerityGridError("Could not confirm the gateway response") from None
        if not response.is_success:
            raise VerityGridError("Gateway rejected the HTTP request", status_code=response.status_code)
        try:
            data = response.json()
            decision = data["decision"]
            if decision not in ("ALLOW", "BLOCK", "REQUIRE_APPROVAL"):
                raise ValueError
            return Result(decision, data.get("execution_status"), data.get("approval_id"), data)
        except (KeyError, TypeError, ValueError):
            raise VerityGridError("Invalid gateway response") from None
