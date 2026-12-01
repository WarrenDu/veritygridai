from hypothesis import given, strategies as st

from app.models import Policy
from app.policies import PolicyEngine
import pytest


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
