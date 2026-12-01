from decimal import Decimal, InvalidOperation

from .models import Policy


class PolicyEngine:
    def evaluate(self, policy: Policy, agent_id: str, tool_name: str, parameters: dict) -> dict:
        rules = policy.rules
        deny_tools = set(rules.get("deny_tools", []))
        allow_tools = set(rules.get("allow_tools", []))
        agent_deny_tools = set(rules.get("agent_denies", {}).get(agent_id, []))
        agent_allow_tools = set(rules.get("agent_allows", {}).get(agent_id, []))

        if tool_name in deny_tools or tool_name in agent_deny_tools:
            return self._result("BLOCK", "EXPLICIT_TOOL_DENY", "The tool is explicitly denied.")
        if tool_name not in allow_tools and tool_name not in agent_allow_tools:
            return self._result("BLOCK", "UNAUTHORIZED_TOOL", "The agent is not permitted to use this tool.")

        if tool_name == "issue_refund":
            try:
                amount = Decimal(str(parameters.get("amount", "0")))
            except InvalidOperation:
                return self._result("BLOCK", "INVALID_AMOUNT", "Refund amount must be numeric.")
            if amount <= 0:
                return self._result("BLOCK", "INVALID_AMOUNT", "Refund amount must be positive.")
            if amount > Decimal(str(rules.get("approval_threshold", "100.00"))):
                return self._result("REQUIRE_APPROVAL", "HUMAN_APPROVAL_REQUIRED", "Refund exceeds the human approval threshold.")
            daily_limit = Decimal(str(rules.get("daily_limit", "500.00")))
            if amount > daily_limit:
                return self._result("BLOCK", "DAILY_LIMIT_EXCEEDED", "Refund exceeds the daily limit.")

        return self._result("ALLOW", "POLICY_ALLOW", "The requested action is authorized.")

    @staticmethod
    def _result(decision: str, code: str, explanation: str) -> dict:
        return {"decision": decision, "reason_codes": [code], "explanation": explanation}
