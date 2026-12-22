import pytest
from pydantic import ValidationError

from app import tool_registry as registry
from app.models import Policy, RegisteredTool
from app.policies import PolicyEngine


def test_contract_is_exact_immutable_and_server_owned():
    tool = registry.get_contract("issue_refund", "1")
    assert tool is registry.REFUND_V1
    assert tool.adapter is registry.Adapter.REFUND
    assert tool.side_effect is registry.SideEffect.FINANCIAL
    assert tool.inputs.model_validate({"order_id": "ORDER-5", "amount": "01.00"}).amount == "01.00"
    with pytest.raises(ValidationError):
        tool.version = "2"
    with pytest.raises(ValueError, match="Duplicate"):
        registry._index(tool, tool)
    for name, version in [("issue_refund", "01"), ("issue_refund", "2"), ("ISSUE_REFUND", "1"), ("other", "1")]:
        assert registry.get_contract(name, version) is None


@pytest.mark.parametrize("change", [
    {"name": "issue refund"}, {"version": "latest"}, {"adapter": "external"},
    {"inputs": dict}, {"side_effect": None}, {"url": "https://example.invalid"},
])
def test_invalid_contract_definitions(change):
    with pytest.raises(ValidationError):
        registry.ToolContract(**{**registry.REFUND_V1.model_dump(), **change})


@pytest.mark.parametrize("change", [
    {"amount": 1}, {"amount": True}, {"amount": None}, {"amount": "0.00"},
    {"amount": "0.001"}, {"amount": "5e1"}, {"amount": "1\n"}, {"amount": "1000000000"},
    {"order_id": "ORDER-1\n"}, {"order_id": ["ORDER-1"]}, {"adapter": "refund"},
    {"version": "1"}, {"side_effect": "read_only"}, {"allow_tools": ["issue_refund"]},
])
def test_refund_inputs_reject_coercion_and_control_fields(change):
    with pytest.raises(ValidationError):
        registry.REFUND_V1.inputs.model_validate({"order_id": "ORDER-1", "amount": "1", **change})


def test_registration_is_scoped_and_never_falls_back_to_another_version(identity_store):
    with identity_store.begin() as db:
        item = RegisteredTool(organization_id="a", name="issue_refund", version="1")
        db.add(item)
        assert registry.resolve_tool(db, "a", item.name) is registry.REFUND_V1
        assert registry.resolve_tool(db, "b", item.name) is None
        item.version = "2"
        assert registry.resolve_tool(db, "a", item.name) is None
        item.version, item.active = "1", False
        assert registry.resolve_tool(db, "a", item.name) is None


def test_order_status_grant_is_independent_of_refund_authority():
    contract = registry.get_contract("get_order_status", "1")
    assert contract is registry.ORDER_STATUS_V1
    assert contract.adapter is registry.Adapter.ORDER_STATUS
    assert contract.side_effect is registry.SideEffect.READ_ONLY
    engine = PolicyEngine()
    rules = {"allow_tools": [], "deny_tools": [], "daily_limit": "100", "approval_threshold": "50",
             "agent_allows": {"reader": [contract.name]}}
    policy = Policy(rules=rules)
    params = {"order_id": "ORDER-1024"}
    assert engine.evaluate(policy, "reader", contract.name, params)["decision"] == "ALLOW"
    assert engine.evaluate(policy, "other", contract.name, params)["reason_codes"] == ["UNAUTHORIZED_TOOL"]
    refund = engine.evaluate(policy, "reader", "issue_refund", {**params, "amount": "1"})
    assert refund["reason_codes"] == ["UNAUTHORIZED_TOOL"]
    policy.rules = {**rules, "agent_denies": {"reader": [contract.name]}}
    assert engine.evaluate(policy, "reader", contract.name, params)["reason_codes"] == ["EXPLICIT_TOOL_DENY"]


def test_policy_grants_do_not_install_contracts_or_enable_new_versions():
    engine = PolicyEngine()
    rules = {"allow_tools": [], "deny_tools": [], "daily_limit": "100", "approval_threshold": "50",
             "agent_allows": {"a": ["issue_refund", "other"]}}
    policy = Policy(rules=rules)
    params = {"order_id": "ORDER-5", "amount": "1"}
    assert engine.evaluate(policy, "a", "issue_refund", params)["decision"] == "ALLOW"
    assert engine.evaluate(policy, "b", "issue_refund", params)["reason_codes"] == ["UNAUTHORIZED_TOOL"]
    assert engine.evaluate(policy, "a", "other", params)["decision"] == "BLOCK"
    assert engine.evaluate(policy, "a", "issue_refund", params, version="2")["decision"] == "BLOCK"
    policy.rules = {**rules, "deny_orders": ["ORDER-5"]}
    result = engine.evaluate(policy, "a", "issue_refund", {**params, "amount": False})
    assert result["reason_codes"] == ["EXPLICIT_RESOURCE_DENY"]
