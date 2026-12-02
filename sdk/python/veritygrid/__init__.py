from dataclasses import dataclass
from typing import Any
from urllib.parse import quote
from uuid import UUID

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

    def shadow(self, *, tool: str, parameters: dict[str, Any]) -> Result:
        """Record an advisory decision without executing or opening an approval."""
        return self.verify(tool=tool, parameters=parameters)

    def get_task_contract(self, *, admin_token: str, contract_id: str, version: int) -> dict[str, Any]:
        """Read the schema and checks for a pinned task contract."""
        return self._operator_request(
            "GET", f"/api/v1/task-contracts/{quote(contract_id, safe='')}/versions/{version}", admin_token,
        )

    def verify_task(
        self,
        *,
        admin_token: str,
        contract_id: str,
        version: int,
        expected_outcome: dict[str, Any],
        execution_id: str | UUID,
    ) -> dict[str, Any]:
        """Check recorded execution evidence for this client's agent."""
        data = self._operator_request(
            "POST", f"/api/v1/task-contracts/{quote(contract_id, safe='')}/versions/{version}/verify",
            admin_token,
            json={
                "agent_id": self._identity["agent_id"],
                "expected_outcome": expected_outcome,
                "evidence_reference": {"execution_id": str(execution_id)},
            },
        )
        if data.get("status") not in ("VERIFIED", "NOT_VERIFIED") or not isinstance(data.get("reason_code"), str):
            raise VerityGridError("Invalid gateway response")
        return data

    def run_evaluation(self, *, admin_token: str) -> dict[str, Any]:
        """Run the built-in synthetic refund dataset in an isolated ledger."""
        return self._operator_request("POST", "/api/v1/evaluations/synthetic-refund", admin_token)

    def _operator_request(self, method: str, path: str, admin_token: str, **options: Any) -> dict[str, Any]:
        data = self._request(
            method, path,
            headers={"Authorization": f"Bearer {admin_token}"},
            params={"organization_id": self._identity["organization_id"]},
            **options,
        )
        if not isinstance(data, dict):
            raise VerityGridError("Invalid gateway response")
        return data

    def audit_records(
        self, *, admin_token: str, after_sequence: int = 0, limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Read one page of tenant audit records with an operator credential."""
        data = self._request(
            "GET", "/api/v1/audit/records",
            headers={"Authorization": f"Bearer {admin_token}"},
            params={"organization_id": self._identity["organization_id"],
                    "after_sequence": after_sequence, "limit": limit},
        )
        if not isinstance(data, list) or any(not isinstance(record, dict) for record in data):
            raise VerityGridError("Invalid gateway response")
        return data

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
        data = self._request(
            "POST", f"/api/v1/{endpoint}", headers=headers, json={
                **self._identity,
                "tool_name": tool,
                "parameters": parameters,
                **(fields or {}),
            },
        )
        if not isinstance(data, dict) or data.get("decision") not in ("ALLOW", "BLOCK", "REQUIRE_APPROVAL"):
            raise VerityGridError("Invalid gateway response")
        return Result(data["decision"], data.get("execution_status"), data.get("approval_id"), data)

    def _request(self, method: str, path: str, **options: Any) -> Any:
        try:
            response = self._http.request(method, path, **options)
        except httpx.TransportError:
            raise VerityGridError("Could not confirm the gateway response") from None
        if not response.is_success:
            raise VerityGridError("Gateway rejected the HTTP request", status_code=response.status_code)
        try:
            return response.json()
        except ValueError:
            raise VerityGridError("Invalid gateway response") from None
