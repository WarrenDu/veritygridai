from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Policy
from .tool_registry import REFUND_V1, OrderID, get_contract


class RefundPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_tools: list[str]
    deny_tools: list[str]
    agent_denies: dict[str, list[str]] = Field(default_factory=dict)
    agent_allows: dict[str, list[str]] = Field(default_factory=dict)
    allow_orders: list[OrderID] | None = None
    deny_orders: list[OrderID] = Field(default_factory=list)
    daily_limit: Decimal = Field(gt=0, decimal_places=2)
    monthly_limit: Decimal | None = Field(default=None, gt=0, decimal_places=2)
    approval_threshold: Decimal = Field(ge=0, decimal_places=2)


def active_refund_policies(db: Session, organization_id: str, agent_id: str) -> list[Policy]:
    return list(db.scalars(select(Policy).filter(
        Policy.organization_id == organization_id,
        Policy.active.is_(True),
        (Policy.agent_id == agent_id) | Policy.agent_id.is_(None),
    ).limit(2)))


class PolicyEngine:
    def evaluate(self, policy: Policy, agent_id: str, tool_name: str, parameters: dict, *, version: str = "1") -> dict:
        try:
            rules = RefundPolicy.model_validate(policy.rules)
        except ValidationError:
            return self._result("BLOCK", "INVALID_POLICY", "The policy does not match the supported schema.")
        deny_tools = set(rules.deny_tools)
        allow_tools = set(rules.allow_tools)
        agent_deny_tools = set(rules.agent_denies.get(agent_id, []))
        agent_allow_tools = set(rules.agent_allows.get(agent_id, []))

        if tool_name in deny_tools or tool_name in agent_deny_tools:
            return self._result("BLOCK", "EXPLICIT_TOOL_DENY", "The tool is explicitly denied.")
        if tool_name not in allow_tools and tool_name not in agent_allow_tools:
            return self._result("BLOCK", "UNAUTHORIZED_TOOL", "The agent is not permitted to use this tool.")

        # Publishing a contract alone must never opt a new tool into refund policy.
        contract = get_contract(tool_name, version)
        if contract is not REFUND_V1:
            return self._result("BLOCK", "UNSUPPORTED_TOOL", "No policy evaluator supports this tool version.")

        amount_error = None
        try:
            inputs = contract.inputs.model_validate(parameters)
        except ValidationError as exc:
            errors = exc.errors(include_input=False, include_context=False, include_url=False)
            if len(errors) != 1 or errors[0]["loc"] != ("amount",) or errors[0]["type"] == "missing":
                return self._result("BLOCK", "INVALID_PARAMETERS", "Provide a valid order identifier and amount.")
            # Preserve resource denial precedence over invalid amounts.
            amount_error = ("Refund amount must be positive." if errors[0]["type"] == "value_error"
                            else "Use a decimal string with up to two fractional digits.")

        order_id = parameters["order_id"]
        if order_id in rules.deny_orders:
            return self._result("BLOCK", "EXPLICIT_RESOURCE_DENY", "The order is explicitly denied.")
        if rules.allow_orders is not None and order_id not in rules.allow_orders:
            return self._result("BLOCK", "UNAUTHORIZED_RESOURCE", "The policy does not permit this order.")
        if amount_error:
            return self._result("BLOCK", "INVALID_AMOUNT", amount_error)
        amount = Decimal(inputs.amount)
        if amount > rules.daily_limit:
            return self._result("BLOCK", "DAILY_LIMIT_EXCEEDED", "Refund exceeds the daily limit.")
        if rules.monthly_limit is not None and amount > rules.monthly_limit:
            return self._result("BLOCK", "MONTHLY_LIMIT_EXCEEDED", "Refund exceeds the monthly limit.")
        if amount > rules.approval_threshold:
            return self._result("REQUIRE_APPROVAL", "HUMAN_APPROVAL_REQUIRED", "Refund exceeds the human approval threshold.")

        return self._result("ALLOW", "POLICY_ALLOW", "The requested action is authorized.")

    @staticmethod
    def _result(decision: str, code: str, explanation: str) -> dict:
        return {"decision": decision, "reason_codes": [code], "explanation": explanation}
