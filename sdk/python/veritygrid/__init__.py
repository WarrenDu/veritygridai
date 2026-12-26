import re
from dataclasses import dataclass, fields
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import quote
from uuid import UUID

import httpx

from .budgets import AgentRefundBudget, OrganizationRefundBudget, RefundBudgetPeriod
from .overview import ActivityDay, OrganizationOverview
from .registry import RegisteredTool, ToolRegistry


SimulationTool = Literal["issue_refund", "get_order_status"]
_SIMULATION_EFFECTS = {"issue_refund": "financial", "get_order_status": "read_only"}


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


@dataclass(frozen=True)
class OrderStatusResult:
    """A synthetic order read. Only a successful lookup includes an order status."""

    decision: Literal["ALLOW", "BLOCK"]
    execution_status: Literal["SUCCEEDED", "BLOCKED"]
    reason_codes: list[str]
    execution_id: str | None = None
    order_status: Literal["processing", "shipped"] | None = None

    @classmethod
    def from_response(cls, data: dict[str, Any]) -> "OrderStatusResult":
        reasons = data.get("reason_codes")
        if (
            data.keys() == {"decision", "execution_status", "reason_codes"}
            and data["decision"] == "BLOCK" and data["execution_status"] == "BLOCKED"
            and isinstance(reasons, list) and reasons
            and all(isinstance(code, str) and code.strip() for code in reasons)
        ):
            return cls("BLOCK", "BLOCKED", reasons)

        execution = data.get("execution")
        if (
            data.keys() != {"decision", "execution_status", "execution_id", "execution"}
            or data["decision"] != "ALLOW" or data["execution_status"] != "SUCCEEDED"
            or not isinstance(data["execution_id"], str)
            or not isinstance(execution, dict) or execution.keys() != {"status", "order_status"}
            or execution["status"] != "SUCCEEDED" or execution["order_status"] not in ("processing", "shipped")
        ):
            raise VerityGridError("Invalid order status response")
        try:
            execution_id = UUID(data["execution_id"])
        except ValueError:
            raise VerityGridError("Invalid order status response") from None
        return cls("ALLOW", "SUCCEEDED", [], str(execution_id), execution["order_status"])


@dataclass(frozen=True)
class SimulationResult:
    """An active policy evaluation with no execution or approval evidence."""

    mode: Literal["SIMULATION"]
    decision: Literal["ALLOW", "BLOCK", "REQUIRE_APPROVAL"]
    reason_codes: list[str]
    explanation: str
    policy_version: str
    tool_version: Literal["1"] | None
    side_effect: Literal["financial", "read_only"] | None

    @classmethod
    def from_response(cls, data: Any, *, tool: SimulationTool = "issue_refund") -> "SimulationResult":
        if not isinstance(data, dict) or data.keys() != {field.name for field in fields(cls)}:
            raise VerityGridError("Invalid simulation response")
        if (
            data["mode"] != "SIMULATION"
            or data["decision"] not in ("ALLOW", "BLOCK", "REQUIRE_APPROVAL")
            or not isinstance(data["reason_codes"], list)
            or not data["reason_codes"]
            or not all(isinstance(code, str) and code.strip() for code in data["reason_codes"])
            or not isinstance(data["explanation"], str)
            or not isinstance(data["policy_version"], str)
            or not data["policy_version"].strip()
        ):
            raise VerityGridError("Invalid simulation response")
        # A pause or missing registration can block before contract resolution.
        contract = (data["tool_version"], data["side_effect"])
        unresolved_block = data["decision"] == "BLOCK" and contract == (None, None)
        if tool not in _SIMULATION_EFFECTS or (not unresolved_block and contract != ("1", _SIMULATION_EFFECTS[tool])):
            raise VerityGridError("Unexpected tool contract in simulation response")
        return cls(**data)


def _agent_timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or "T" not in value:
        raise ValueError
    parsed = datetime.fromisoformat(value)
    # SQLite can return these gateway UTC timestamps without an offset.
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


ActivityKind = Literal["verification", "approval", "execution", "credential"]
_ACTIVITY_OUTCOMES = {
    "verification": ("ALLOW", "BLOCK", "REQUIRE_APPROVAL"),
    "approval": ("PENDING", "APPROVED", "REJECTED"),
    "execution": ("SUCCEEDED", "FAILED"),
    "credential": ("agent_registered", "agent_credential_rotated", "agent_disabled"),
}


@dataclass(frozen=True)
class AgentActivity:
    """One source record, with its stored outcome at the time of the request."""

    id: str
    kind: ActivityKind
    created_at: datetime
    outcome: str
    tool_name: str | None

    @classmethod
    def from_response(cls, data: Any) -> "AgentActivity":
        if not isinstance(data, dict) or data.keys() != {field.name for field in fields(cls)}:
            raise VerityGridError("Invalid agent activity")
        kind, tool = data["kind"], data["tool_name"]
        if (
            not isinstance(data["id"], str) or not data["id"].strip()
            or not isinstance(kind, str) or data["outcome"] not in _ACTIVITY_OUTCOMES.get(kind, ())
            or (kind == "credential" and tool is not None)
            or (kind != "credential" and not isinstance(tool, str))
        ):
            raise VerityGridError("Invalid agent activity")
        try:
            created = _agent_timestamp(data["created_at"])
        except (ValueError, OverflowError):
            raise VerityGridError("Invalid agent activity") from None
        return cls(data["id"], kind, created, data["outcome"], tool)


@dataclass(frozen=True)
class AgentSummary:
    """One organization agent. Active describes the agent, not the credential."""

    id: str
    organization_id: str
    name: str
    active: bool
    disabled_at: datetime | None

    @classmethod
    def from_response(cls, data: Any, *, organization_id: str) -> "AgentSummary":
        if (
            not isinstance(data, dict) or data.keys() != {field.name for field in fields(cls)}
            or data["organization_id"] != organization_id
            or not isinstance(data["id"], str) or not data["id"].strip()
            or not isinstance(data["name"], str) or not isinstance(data["active"], bool)
        ):
            raise VerityGridError("Invalid agent summary")
        disabled = data["disabled_at"]
        if disabled is not None:
            if data["active"]:
                raise VerityGridError("Invalid agent summary")
            try:
                disabled = _agent_timestamp(disabled)
            except (ValueError, OverflowError):
                raise VerityGridError("Invalid agent summary") from None
        return cls(data["id"], organization_id, data["name"], data["active"], disabled)


def _utc_timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class ApprovalRequest:
    """A reviewer queue entry. An approved request can still be unused."""

    id: str
    agent_id: str
    session_id: str
    tool_name: SimulationTool
    tool_version: str | None
    side_effect: Literal["financial", "read_only"] | None
    approval_reason: str | None
    order_id: str
    amount: Decimal | None
    policy_version: str
    status: Literal["PENDING", "APPROVED", "REJECTED", "EXPIRED"]
    comment: str | None
    expires_at: datetime
    consumed_at: datetime | None
    created_at: datetime

    @classmethod
    def _parse(cls, row: Any) -> "ApprovalRequest":
        keys = {field.name for field in fields(cls)} - {"order_id", "amount"} | {"parameters"}
        if not isinstance(row, dict) or row.keys() != keys:
            raise ValueError
        for key in ("id", "agent_id", "session_id", "policy_version"):
            if not isinstance(row[key], str) or not row[key].strip():
                raise ValueError
        tool, params = row["tool_name"], row["parameters"]
        if not isinstance(tool, str) or tool not in _SIMULATION_EFFECTS or not isinstance(params, dict):
            raise ValueError
        version, effect, reason = row["tool_version"], row["side_effect"], row["approval_reason"]
        # Refunds recorded before contract metadata was introduced have three nulls.
        if tool != "issue_refund" or (version, effect, reason) != (None, None, None):
            if version != "1" or effect != _SIMULATION_EFFECTS[tool] or not isinstance(reason, str) or not reason.strip():
                raise ValueError
        expected = {"order_id", "amount"} if tool == "issue_refund" else {"order_id"}
        if params.keys() != expected or not isinstance(params["order_id"], str) or not re.fullmatch(
            r"ORDER-[0-9]{1,12}", params["order_id"]
        ):
            raise ValueError
        amount = None
        if tool == "issue_refund":
            raw = params["amount"]
            if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", raw):
                raise ValueError
            amount = Decimal(raw)
            if amount <= 0:
                raise ValueError
        if row["status"] not in ("PENDING", "APPROVED", "REJECTED", "EXPIRED"):
            raise ValueError
        if row["comment"] is not None and not isinstance(row["comment"], str):
            raise ValueError
        created, expires = _utc_timestamp(row["created_at"]), _utc_timestamp(row["expires_at"])
        consumed = None if row["consumed_at"] is None else _agent_timestamp(row["consumed_at"])
        if created >= expires or (consumed is not None and (row["status"] != "APPROVED" or consumed < created)):
            raise ValueError
        return cls(row["id"], row["agent_id"], row["session_id"], tool, version, effect, reason,
                   params["order_id"], amount, row["policy_version"], row["status"], row["comment"],
                   expires, consumed, created)


@dataclass(frozen=True)
class RefundHold:
    """An unresolved refund reservation, not evidence of a successful refund."""

    operation_id: str
    agent_id: str
    adapter_id: str
    order_id: str
    amount: Decimal
    decision_id: str
    reserved_at: datetime

    @classmethod
    def from_response(cls, data: Any) -> "RefundHold":
        if (
            not isinstance(data, dict) or data.keys() != {field.name for field in fields(cls)}
            or any(not isinstance(value, str) or not value.strip() for value in data.values())
            or not re.fullmatch(r"ORDER-[0-9]{1,12}", data["order_id"])
            or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", data["amount"])
        ):
            raise VerityGridError("Invalid refund hold")
        try:
            reserved_at = _utc_timestamp(data["reserved_at"])
        except (ValueError, OverflowError):
            raise VerityGridError("Invalid refund hold") from None
        amount = Decimal(data["amount"])
        if amount <= 0:
            raise VerityGridError("Invalid refund hold")
        return cls(data["operation_id"], data["agent_id"], data["adapter_id"], data["order_id"],
                   amount, data["decision_id"], reserved_at)


@dataclass(frozen=True)
class CredentialStatus:
    """An administrator's snapshot of the configured agent's current grant."""

    status: Literal["ACTIVE", "EXPIRED", "DISABLED", "LEGACY"]
    scopes: tuple[Literal["simulate", "verify", "execute"], ...] | None
    expires_at: datetime | None
    checked_at: datetime

    @classmethod
    def from_response(cls, data: dict[str, Any]) -> "CredentialStatus":
        if data.keys() != {field.name for field in fields(cls)}:
            raise VerityGridError("Invalid credential status response")
        status, scopes = data["status"], data["scopes"]
        try:
            checked = _utc_timestamp(data["checked_at"])
            expiry = _utc_timestamp(data["expires_at"]) if data["expires_at"] is not None else None
        except (ValueError, OverflowError):
            raise VerityGridError("Invalid credential status response") from None
        if scopes is None and expiry is None and status in ("LEGACY", "DISABLED"):
            return cls(status, None, None, checked)
        if (
            expiry is None or status not in ("ACTIVE", "EXPIRED", "DISABLED")
            or not isinstance(scopes, list) or not scopes
            or any(scope not in ("simulate", "verify", "execute") for scope in scopes)
            or len(set(scopes)) != len(scopes)
            or (status == "ACTIVE" and expiry <= checked)
            or (status == "EXPIRED" and expiry > checked)
        ):
            raise VerityGridError("Invalid credential status response")
        return cls(status, tuple(scopes), expiry, checked)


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

    def simulate(
        self, *, tool: SimulationTool, parameters: dict[str, Any], tool_version: Literal["1"] = "1",
    ) -> SimulationResult:
        """Evaluate active policy and check the server-selected contract."""
        if tool not in _SIMULATION_EFFECTS or tool_version != "1":
            raise ValueError("Unsupported simulation tool or version")
        data = self._request(
            "POST", "/api/v1/simulate",
            headers={"Authorization": f"Bearer {self._api_key}"},
            json={**self._identity, "tool_name": tool, "parameters": parameters},
        )
        return SimulationResult.from_response(data, tool=tool)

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

    @staticmethod
    def _validate_operator_page(token: str, limit: int, offset: int, *, reviewer: bool = False) -> None:
        if not isinstance(token, str) or not token.strip():
            raise ValueError("A reviewer token is required" if reviewer else "An administrator token is required")
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ValueError("Expected a limit of 1 to 100 and a nonnegative offset")

    def list_approvals(
        self, *, reviewer_token: str, pending_only: bool = False, limit: int = 50, offset: int = 0,
    ) -> list[ApprovalRequest]:
        """Read one newest-first page of requests without making a review decision."""
        self._validate_operator_page(reviewer_token, limit, offset, reviewer=True)
        if type(pending_only) is not bool:
            raise ValueError("Expected a boolean pending_only filter")
        data = self._request(
            "GET", "/api/v1/approvals", headers={"Authorization": f"Bearer {reviewer_token}"},
            params={"organization_id": self._identity["organization_id"], "pending_only": pending_only,
                    "limit": limit, "offset": offset},
        )
        if not isinstance(data, list) or len(data) > limit:
            raise VerityGridError("Invalid approval page")
        try:
            requests = [ApprovalRequest._parse(row) for row in data]
        except (ValueError, OverflowError):
            raise VerityGridError("Invalid approval page") from None
        if len({item.id for item in requests}) != len(requests) or (
            pending_only and any(item.status != "PENDING" for item in requests)
        ):
            raise VerityGridError("Invalid approval page")
        return requests

    def list_refund_holds(
        self, *, admin_token: str, agent_id: str | None = None, limit: int = 50, offset: int = 0,
    ) -> list[RefundHold]:
        """Read open holds oldest first for the organization or one explicitly selected agent."""
        self._validate_operator_page(admin_token, limit, offset)
        params = {"organization_id": self._identity["organization_id"], "limit": limit, "offset": offset}
        if agent_id is not None:
            if not isinstance(agent_id, str) or not agent_id.strip() or len(agent_id) > 36:
                raise ValueError("Invalid agent ID")
            params["agent_id"] = agent_id
        data = self._request(
            "GET", "/api/v1/refund-holds",
            headers={"Authorization": f"Bearer {admin_token}"},
            params=params,
        )
        if not isinstance(data, list) or len(data) > limit:
            raise VerityGridError("Invalid refund hold page")
        holds = [RefundHold.from_response(row) for row in data]
        if len({hold.operation_id for hold in holds}) != len(holds) or (
            agent_id is not None and any(hold.agent_id != agent_id for hold in holds)
        ):
            raise VerityGridError("Invalid refund hold page")
        return holds

    def list_agents(
        self, *, admin_token: str, credential_status: Literal["expired", "expiring", "legacy"] | None = None,
        limit: int = 50, offset: int = 0,
    ) -> list[AgentSummary]:
        """Read one organization page. Credential filters include active agents only."""
        self._validate_operator_page(admin_token, limit, offset)
        if credential_status not in (None, "expired", "expiring", "legacy"):
            raise ValueError("Invalid credential status filter")
        organization = self._identity["organization_id"]
        params = {"organization_id": organization, "limit": limit, "offset": offset}
        if credential_status is not None:
            params["credential_status"] = credential_status
        data = self._request(
            "GET", "/api/v1/agents", headers={"Authorization": f"Bearer {admin_token}"}, params=params,
        )
        if not isinstance(data, list) or len(data) > limit:
            raise VerityGridError("Invalid agent page")
        agents = [AgentSummary.from_response(row, organization_id=organization) for row in data]
        if len({agent.id for agent in agents}) != len(agents) or (
            credential_status is not None and any(not agent.active for agent in agents)
        ):
            raise VerityGridError("Invalid agent page")
        return agents

    def _agent_path(self, agent_id: str | None) -> str:
        target = self._identity["agent_id"] if agent_id is None else agent_id
        if not isinstance(target, str) or not target.strip() or target in (".", "..") or "/" in target:
            raise ValueError("Invalid agent ID")
        return f"/api/v1/agents/{quote(target, safe='')}"

    def agent_activity(
        self, *, admin_token: str, agent_id: str | None = None, limit: int = 50, offset: int = 0,
        kind: ActivityKind | None = None, tool_name: str | None = None,
    ) -> list[AgentActivity]:
        """Read a newest-first page filtered by record kind and exact tool name before pagination."""
        self._validate_operator_page(admin_token, limit, offset)
        params = {"organization_id": self._identity["organization_id"], "limit": limit, "offset": offset}
        if kind is not None:
            if not isinstance(kind, str) or kind not in _ACTIVITY_OUTCOMES:
                raise ValueError("Invalid activity kind")
            params["kind"] = kind
        if tool_name is not None:
            if not isinstance(tool_name, str) or not 1 <= len(tool_name) <= 200:
                raise ValueError("Expected a tool name of 1 to 200 characters")
            params["tool_name"] = tool_name
        data = self._request(
            "GET", f"{self._agent_path(agent_id)}/activity",
            headers={"Authorization": f"Bearer {admin_token}"},
            params=params,
        )
        if not isinstance(data, list) or len(data) > limit:
            raise VerityGridError("Invalid agent activity page")
        items = [AgentActivity.from_response(row) for row in data]
        if any(
            (kind is not None and item.kind != kind) or (tool_name is not None and item.tool_name != tool_name)
            for item in items
        ):
            raise VerityGridError("Activity page does not match the requested filters")
        if len({(item.kind, item.id) for item in items}) != len(items):
            raise VerityGridError("Invalid agent activity page")
        return items

    def credential_status(self, *, admin_token: str, agent_id: str | None = None) -> CredentialStatus:
        """Read a grant in this organization, defaulting to the configured agent."""
        if not isinstance(admin_token, str) or not admin_token.strip():
            raise ValueError("An administrator token is required")
        data = self._operator_request("GET", f"{self._agent_path(agent_id)}/credential-status", admin_token)
        return CredentialStatus.from_response(data)

    def agent_refund_budget(self, *, admin_token: str, agent_id: str | None = None) -> AgentRefundBudget:
        """Read the selected agent's spending, reservations and policy limits."""
        if not isinstance(admin_token, str) or not admin_token.strip():
            raise ValueError("An administrator token is required")
        data = self._operator_request("GET", f"{self._agent_path(agent_id)}/budget", admin_token)
        try:
            return AgentRefundBudget._parse(data)
        except (ValueError, OverflowError):
            raise VerityGridError("Invalid agent refund budget") from None

    def _organization_get(self, resource: str, admin_token: str, *, params: dict[str, int] | None = None) -> Any:
        if not isinstance(admin_token, str) or not admin_token.strip():
            raise ValueError("An administrator token is required")
        organization = self._identity["organization_id"]
        if not isinstance(organization, str) or not organization.strip() or organization in (".", "..") or "/" in organization:
            raise ValueError("Invalid organization ID")
        return self._request(
            "GET", f"/api/v1/organizations/{quote(organization, safe='')}/{resource}",
            headers={"Authorization": f"Bearer {admin_token}"},
            params=params,
        )

    def organization_overview(self, *, admin_token: str, days: Literal[7, 30] = 7) -> OrganizationOverview:
        """Read decision counts through the current UTC day and current organization totals."""
        if type(days) is not int or days not in (7, 30):
            raise ValueError("Choose 7 or 30 UTC days")
        data = self._organization_get("overview", admin_token, params={"days": days})
        try:
            return OrganizationOverview._parse(data, days)
        except (ValueError, OverflowError):
            raise VerityGridError("Invalid organization overview") from None

    def organization_tools(self, *, admin_token: str) -> ToolRegistry:
        """Read the organization's registrations and pause state without changing them."""
        data = self._organization_get("tools", admin_token)
        try:
            return ToolRegistry._parse(data, self._identity["organization_id"])
        except ValueError:
            raise VerityGridError("Invalid tool registry") from None

    def organization_refund_budget(self, *, admin_token: str) -> OrganizationRefundBudget:
        """Read the configured organization's shared refund budget."""
        data = self._organization_get("budget", admin_token)
        try:
            return OrganizationRefundBudget._parse(data)
        except (ValueError, OverflowError):
            raise VerityGridError("Invalid organization refund budget") from None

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

    @staticmethod
    def _validate_order_read(order_id: str, idempotency_key: str, tool_version: str) -> None:
        if tool_version != "1":
            raise ValueError("Unsupported order status version")
        if not isinstance(order_id, str) or not re.fullmatch(r"ORDER-[0-9]{1,12}", order_id):
            raise ValueError("Invalid order_id")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
            raise ValueError("Invalid idempotency_key")

    def request_order_status_approval(
        self, *, order_id: str, idempotency_key: str, tool_version: Literal["1"] = "1",
    ) -> Result:
        """Ask a reviewer to authorize one lookup. Keep the returned ID in the host."""
        self._validate_order_read(order_id, idempotency_key, tool_version)
        result = self._post("execute", "get_order_status", {"order_id": order_id}, fields={
            "credential": self._api_key, "idempotency_key": idempotency_key, "request_read_approval": True,
        })
        if result.decision == "BLOCK":
            OrderStatusResult.from_response(result.data)
        elif (
            result.decision != "REQUIRE_APPROVAL" or result.execution_status != "BLOCKED"
            or result.data.keys() != {"decision", "execution_status", "approval_id"}
            or not isinstance(result.approval_id, str) or not result.approval_id.strip()
        ):
            raise VerityGridError("Invalid order review response")
        return result

    def get_order_status(
        self, *, order_id: str, idempotency_key: str, tool_version: Literal["1"] = "1",
        approval_id: str | None = None,
    ) -> OrderStatusResult:
        """Read a synthetic order through the gateway, rechecking access on every call."""
        self._validate_order_read(order_id, idempotency_key, tool_version)
        result = self.execute(
            tool="get_order_status", parameters={"order_id": order_id}, idempotency_key=idempotency_key,
            approval_id=approval_id,
        )
        return OrderStatusResult.from_response(result.data)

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
        if (not isinstance(data, dict) or "mode" in data
                or data.get("decision") not in ("ALLOW", "BLOCK", "REQUIRE_APPROVAL")):
            raise VerityGridError("Invalid gateway response")
        if endpoint == "verify" and any(data.get(key) is not None for key in (
            "execution_status", "execution_id", "execution", "approval_id",
        )):
            raise VerityGridError("Invalid verification response")
        if endpoint == "execute" and tool == "issue_refund":
            expected = ("SUCCEEDED", "FAILED", "PENDING") if data["decision"] == "ALLOW" else ("BLOCKED",)
            if data.get("execution_status") not in expected:
                raise VerityGridError("Invalid execution response")
            if data["decision"] == "REQUIRE_APPROVAL":
                if not isinstance(data.get("approval_id"), str) or not data["approval_id"].strip():
                    raise VerityGridError("Invalid execution response")
            elif data.get("approval_id") is not None:
                raise VerityGridError("Invalid execution response")
            if data["execution_status"] in ("BLOCKED", "PENDING") and (
                data.get("execution_id") is not None or data.get("execution") is not None
            ):
                raise VerityGridError("Invalid execution response")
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
