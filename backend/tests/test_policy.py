from hypothesis import given, strategies as st

from app.models import Policy
from app.policies import PolicyEngine, RefundPolicy
import pytest


def test_effect_rules_legacy_publication_and_unknown_evaluator(monkeypatch):
    from app.tool_registry import REFUND_V1

    rules = {"allow_tools": ["issue_refund"], "deny_tools": [], "daily_limit": "200", "approval_threshold": "100"}
    stored = RefundPolicy.model_validate(rules).stored_rules()
    assert not {"effect_rules", "tool_order_scopes"} & stored.keys()
    future = REFUND_V1.model_copy(update={"version": "2"})
    monkeypatch.setattr("app.policies.get_contract", lambda name, version: future)
    policy = Policy(rules={**rules, "effect_rules": {"financial": "REQUIRE_APPROVAL"}})
    result = PolicyEngine().evaluate(policy, "agent", "issue_refund", {"order_id": "ORDER-1", "amount": "2"}, version="2")
    assert result["decision"] == "BLOCK" and result["reason_codes"] == ["UNSUPPORTED_TOOL"]


@pytest.mark.parametrize(("overrides", "amount", "reason"), [
    ({}, "5", "EFFECT_APPROVAL_REQUIRED"),
    ({"effect_rules": {"write": "BLOCK"}}, "5", "POLICY_ALLOW"),
    ({"effect_rules": {"financial": "BLOCK"}}, "101", "EXPLICIT_EFFECT_DENY"),
    ({"effect_rules": {"financial": "ALLOW"}}, "5", "INVALID_POLICY"),
    ({"effect_rules": {"unknown": "BLOCK"}}, "5", "INVALID_POLICY"),
    ({"effect_rules": {"financial": True}}, "5", "INVALID_POLICY"),
    ({"allow_tools": []}, "5", "UNAUTHORIZED_TOOL"),
    ({"agent_denies": {"agent": ["issue_refund"]}}, "5", "EXPLICIT_TOOL_DENY"),
    ({"deny_orders": ["ORDER-1"]}, "5", "EXPLICIT_RESOURCE_DENY"),
    ({"allow_orders": []}, "5", "UNAUTHORIZED_RESOURCE"),
    ({"tool_order_scopes": {"issue_refund": {"allow_orders": []}}}, "5", "UNAUTHORIZED_RESOURCE"),
    ({}, "0", "INVALID_AMOUNT"),
    ({}, "101", "HUMAN_APPROVAL_REQUIRED"),
    ({}, "201", "DAILY_LIMIT_EXCEEDED"),
    ({"monthly_limit": "150"}, "151", "MONTHLY_LIMIT_EXCEEDED"),
])
def test_effect_rules_only_tighten_authorization(overrides, amount, reason):
    policy = Policy(rules={
        "allow_tools": ["issue_refund"], "deny_tools": [], "daily_limit": "200",
        "approval_threshold": "100", "effect_rules": {"financial": "REQUIRE_APPROVAL"}, **overrides,
    })
    result = PolicyEngine().evaluate(policy, "agent", "issue_refund", {"order_id": "ORDER-1", "amount": amount})
    assert result["reason_codes"] == [reason]


@pytest.mark.parametrize("tool, effect", [("issue_refund", "financial"), ("get_order_status", "read_only")])
@pytest.mark.parametrize("restriction, reason", [
    ("tool", "EXPLICIT_TOOL_DENY"), ("shared_order", "EXPLICIT_RESOURCE_DENY"),
    ("tool_order", "EXPLICIT_RESOURCE_DENY"), ("scope", "UNAUTHORIZED_RESOURCE"),
])
def test_agent_grant_and_effect_review_cannot_override_denials(tool, effect, restriction, reason):
    rules = {
        "allow_tools": [], "deny_tools": [], "agent_allows": {"agent": [tool]},
        "daily_limit": "100", "approval_threshold": "50", "effect_rules": {effect: "REQUIRE_APPROVAL"},
        "allow_orders": ["ORDER-1"], "tool_order_scopes": {tool: {"allow_orders": ["ORDER-1"]}},
    }
    if restriction == "tool":
        rules["deny_tools"] = [tool]
    elif restriction == "shared_order":
        rules["deny_orders"] = ["ORDER-1"]
    elif restriction == "tool_order":
        rules["tool_order_scopes"][tool]["deny_orders"] = ["ORDER-1"]
    else:
        rules["allow_orders"] = []
    params = {"order_id": "ORDER-1"}
    if tool == "issue_refund":
        params["amount"] = "10.00"
    result = PolicyEngine().evaluate(Policy(rules=rules), "agent", tool, params)
    assert result["decision"] == "BLOCK" and result["reason_codes"] == [reason]


@given(st.integers(min_value=1, max_value=100_000))
def test_explicit_deny_overrides_allow(cents):
    tool = "issue_refund"
    policy = Policy(rules={
        "allow_tools": [tool],
        "deny_tools": [tool],
        "daily_limit": "500.00",
        "approval_threshold": "100.00",
    })
    result = PolicyEngine().evaluate(policy, "agent", tool, {
        "order_id": "ORDER-1024", "amount": f"{cents // 100}.{cents % 100:02d}",
    })
    assert result["decision"] == "BLOCK"
    assert result["reason_codes"] == ["EXPLICIT_TOOL_DENY"]


@pytest.mark.parametrize(("amount", "decision"), [
    ("99.99", "ALLOW"), ("100.00", "ALLOW"), ("100.01", "REQUIRE_APPROVAL"),
    ("200.00", "REQUIRE_APPROVAL"), ("200.01", "BLOCK"), ("NaN", "BLOCK"), ("1.005", "BLOCK"),
])
def test_refund_policy_thresholds_and_invalid_amounts(amount, decision):
    policy = Policy(rules={
        "allow_tools": ["issue_refund"], "deny_tools": [],
        "daily_limit": "200.00", "approval_threshold": "100.00",
    })
    result = PolicyEngine().evaluate(policy, "agent", "issue_refund", {
        "order_id": "ORDER-1024", "amount": amount,
    })
    assert result["decision"] == decision


@pytest.mark.parametrize(("resource_rules", "code"), [
    ({}, "HUMAN_APPROVAL_REQUIRED"),
    ({"allow_orders": []}, "UNAUTHORIZED_RESOURCE"),
    ({"allow_orders": ["ORDER-2000"]}, "UNAUTHORIZED_RESOURCE"),
    ({"allow_orders": ["ORDER-1024"]}, "HUMAN_APPROVAL_REQUIRED"),
    ({"allow_orders": ["ORDER-1024"], "deny_orders": ["ORDER-1024"]}, "EXPLICIT_RESOURCE_DENY"),
    ({"allow_orders": ["ORDER-*"]}, "INVALID_POLICY"),
    ({"deny_orders": ["ORDER-1024\n"]}, "INVALID_POLICY"),
    ({"tool_order_scopes": {"get_order_status": {"allow_orders": []}}}, "HUMAN_APPROVAL_REQUIRED"),
    ({"tool_order_scopes": {"issue_refund": {"allow_orders": ["ORDER-1024"]}}}, "HUMAN_APPROVAL_REQUIRED"),
    ({"allow_orders": [], "tool_order_scopes": {"issue_refund": {"allow_orders": ["ORDER-1024"]}}},
     "UNAUTHORIZED_RESOURCE"),
    ({"allow_orders": [], "tool_order_scopes": {"issue_refund": {"deny_orders": ["ORDER-1024"]}}},
     "EXPLICIT_RESOURCE_DENY"),
    ({"tool_order_scopes": {"unknown": {}}}, "INVALID_POLICY"),
    ({"tool_order_scopes": {"issue_refund": {"daily_limit": "1000"}}}, "INVALID_POLICY"),
])
def test_refund_resource_policy(resource_rules, code):
    policy = Policy(rules={
        "allow_tools": ["issue_refund"], "deny_tools": [], "daily_limit": "500.00",
        "approval_threshold": "100.00", **resource_rules,
    })
    result = PolicyEngine().evaluate(policy, "agent", "issue_refund", {
        "order_id": "ORDER-1024", "amount": "150.00",
    })
    assert result["reason_codes"] == [code]
