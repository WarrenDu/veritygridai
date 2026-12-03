import re
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Policy


ORDER_ID_PATTERN = r"^ORDER-[0-9]{1,12}$"
OrderID = Annotated[str, StringConstraints(strict=True, pattern=ORDER_ID_PATTERN)]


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
    def evaluate(self, policy: Policy, agent_id: str, tool_name: str, parameters: dict) -> dict:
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

        if tool_name == "issue_refund":
            order_id = parameters.get("order_id")
            amount_text = parameters.get("amount")
            if (parameters.keys() != {"order_id", "amount"} or not isinstance(order_id, str)
                    or not re.fullmatch(ORDER_ID_PATTERN, order_id)):
                return self._result("BLOCK", "INVALID_PARAMETERS", "Provide a valid order identifier and amount.")
            if order_id in rules.deny_orders:
                return self._result("BLOCK", "EXPLICIT_RESOURCE_DENY", "The order is explicitly denied.")
            if rules.allow_orders is not None and order_id not in rules.allow_orders:
                return self._result("BLOCK", "UNAUTHORIZED_RESOURCE", "The policy does not permit this order.")
            if not isinstance(amount_text, str) or not re.fullmatch(r"[0-9]{1,9}(\.[0-9]{1,2})?", amount_text):
                return self._result("BLOCK", "INVALID_AMOUNT", "Use a decimal string with up to two fractional digits.")
            amount = Decimal(amount_text)
            if amount <= 0:
                return self._result("BLOCK", "INVALID_AMOUNT", "Refund amount must be positive.")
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
