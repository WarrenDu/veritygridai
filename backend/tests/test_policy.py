from hypothesis import given, strategies as st

from app.models import Policy
from app.policies import PolicyEngine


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
