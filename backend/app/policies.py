from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Policy
from .tool_registry import ORDER_STATUS_V1, REFUND_V1, OrderID, SideEffect, get_contract


class ToolPermissions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_tools: list[str]
    deny_tools: list[str]
    agent_denies: dict[str, list[str]] = Field(default_factory=dict)
    agent_allows: dict[str, list[str]] = Field(default_factory=dict)
    effect_rules: dict[SideEffect, Literal["BLOCK", "REQUIRE_APPROVAL"]] = Field(default_factory=dict)


class OrderScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_orders: list[OrderID] | None = None
    deny_orders: list[OrderID] = Field(default_factory=list)


class RefundPolicy(ToolPermissions, OrderScope):
    tool_order_scopes: dict[Literal["issue_refund", "get_order_status"], OrderScope] = Field(default_factory=dict)
    daily_limit: Decimal = Field(gt=0, decimal_places=2)
    monthly_limit: Decimal | None = Field(default=None, gt=0, decimal_places=2)
    approval_threshold: Decimal = Field(ge=0, decimal_places=2)

    def stored_rules(self) -> dict:
        # Omit unused extensions so earlier gateways can still read legacy policies.
        unused = {key for key in ("effect_rules", "tool_order_scopes") if not getattr(self, key)}
        return self.model_dump(mode="json", exclude=unused)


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
        if tool_name in rules.deny_tools or tool_name in rules.agent_denies.get(agent_id, ()):
            return self._result("BLOCK", "EXPLICIT_TOOL_DENY", "The tool is explicitly denied.")
        if tool_name not in rules.allow_tools and tool_name not in rules.agent_allows.get(agent_id, ()):
            return self._result("BLOCK", "UNAUTHORIZED_TOOL", "The agent is not permitted to use this tool.")

        contract = get_contract(tool_name, version)
        if contract is None:
            return self._result("BLOCK", "UNSUPPORTED_TOOL", "The tool contract is unavailable.")
        restriction = rules.effect_rules.get(contract.side_effect)
        if restriction == "BLOCK":
            return self._result("BLOCK", "EXPLICIT_EFFECT_DENY", "The policy denies this class of action.")

        # Every contract needs an explicit evaluator, even when its effect requires review.
        if contract is REFUND_V1:
            result = self._evaluate_refund(rules, parameters)
        elif contract is ORDER_STATUS_V1:
            try:
                inputs = ORDER_STATUS_V1.inputs.model_validate(parameters)
            except ValidationError:
                return self._result("BLOCK", "INVALID_PARAMETERS", "Provide only a valid order identifier.")
            result = self._order_denial(rules, contract.name, inputs.order_id) or self._result(
                "ALLOW", "POLICY_ALLOW", "The policy permits this order status request."
            )
        else:
            return self._result("BLOCK", "UNSUPPORTED_TOOL", "No policy evaluator supports this tool version.")
        if result["decision"] == "ALLOW" and restriction == "REQUIRE_APPROVAL":
            return self._result("REQUIRE_APPROVAL", "EFFECT_APPROVAL_REQUIRED",
                                "The policy requires approval for this class of action.")
        return result

    def _order_denial(self, rules: RefundPolicy, tool_name: str, order_id: str) -> dict | None:
        # Check both deny lists before intersecting the applicable allow lists.
        scope = rules.tool_order_scopes.get(tool_name)
        scopes = (rules, scope) if scope is not None else (rules,)
        if any(order_id in s.deny_orders for s in scopes):
            return self._result("BLOCK", "EXPLICIT_RESOURCE_DENY", "The order is explicitly denied.")
        if any(s.allow_orders is not None and order_id not in s.allow_orders for s in scopes):
            return self._result("BLOCK", "UNAUTHORIZED_RESOURCE", "The policy does not permit this order.")
        return None

    def _evaluate_refund(self, rules: RefundPolicy, parameters: dict) -> dict:
        amount_error = None
        try:
            inputs = REFUND_V1.inputs.model_validate(parameters)
        except ValidationError as exc:
            errors = exc.errors(include_input=False, include_context=False, include_url=False)
            if len(errors) != 1 or errors[0]["loc"] != ("amount",) or errors[0]["type"] == "missing":
                return self._result("BLOCK", "INVALID_PARAMETERS", "Provide a valid order identifier and amount.")
            # Preserve resource denial precedence over invalid amounts.
            amount_error = ("Refund amount must be positive." if errors[0]["type"] == "value_error"
                            else "Use a decimal string with up to two fractional digits.")

        denial = self._order_denial(rules, REFUND_V1.name, parameters["order_id"])
        if denial:
            return denial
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
