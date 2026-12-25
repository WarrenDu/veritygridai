from datetime import datetime, timezone
from decimal import Decimal, localcontext

import httpx
import pytest

from veritygrid import AgentRefundBudget, OrganizationRefundBudget, VerityGrid, VerityGridError


DAILY = {"spent": "40.01", "reserved": "20.03", "limit": "100.00", "remaining": "39.96",
         "resets_at": "2027-01-01T00:00:00Z"}
MONTHLY = {**DAILY, "spent": "120.11", "limit": None, "remaining": None}
PERIODS = {"as_of": "2026-12-31T19:00:00Z", "daily": DAILY, "monthly": MONTHLY}
AGENT = {**PERIODS, "policy_version": "v3", "policy_status": "ACTIVE"}
SHARED = {**PERIODS, "version": 8}


def client(handler):
    return VerityGrid("agent-secret", organization_id="demo org", agent_id="default", session_id="private",
                      transport=httpx.MockTransport(handler))


def test_budget_scope_decimal_precision_and_utc_year_rollover():
    calls = []

    def respond(request):
        assert request.method == "GET" and not request.content
        assert request.headers["Authorization"] == "Bearer operator"
        calls.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, json=AGENT if "/agents/" in request.url.path else SHARED)

    with client(respond) as sdk, localcontext() as ctx:
        ctx.prec = 2
        selected = sdk.agent_refund_budget(admin_token="operator", agent_id="other agent")
        shared = sdk.organization_refund_budget(admin_token="operator")
        assert sdk.agent_refund_budget(admin_token="operator") == selected
    assert calls == [
        ("/api/v1/agents/other agent/budget", {"organization_id": "demo org"}),
        ("/api/v1/organizations/demo org/budget", {}),
        ("/api/v1/agents/default/budget", {"organization_id": "demo org"}),
    ]
    assert isinstance(selected, AgentRefundBudget) and selected.policy_version == "v3"
    assert isinstance(shared, OrganizationRefundBudget) and shared.version == 8
    assert shared.daily == selected.daily
    assert selected.daily.remaining == Decimal("39.96")
    assert selected.daily.reserved == Decimal("20.03")
    assert selected.monthly.limit is selected.monthly.remaining is None
    assert shared.monthly.resets_at == datetime(2027, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("status,version", [("NO_POLICY", None), ("MULTIPLE_POLICIES", None), ("INVALID_POLICY", "v1")])
def test_unavailable_policy_keeps_spending_without_limits(status, version):
    data = {**AGENT, "daily": MONTHLY, "policy_version": version, "policy_status": status}
    with client(lambda _: httpx.Response(200, json=data)) as sdk:
        result = sdk.agent_refund_budget(admin_token="operator")
    assert result.policy_status == status and result.daily.spent == Decimal("120.11")
    assert result.daily.remaining is None


def test_scientific_policy_limits_and_trailing_zeroes_preserve_cents():
    data = {**AGENT, "daily": {**DAILY, "spent": "40.010", "limit": "1E+3", "remaining": "939.96"}}
    with client(lambda _: httpx.Response(200, json=data)) as sdk:
        assert sdk.agent_refund_budget(admin_token="operator").daily.limit == Decimal(1000)


def test_lowered_shared_limit_floors_remaining_at_zero():
    data = {**SHARED, "monthly": {**MONTHLY, "limit": "100", "remaining": "0"}}
    with client(lambda _: httpx.Response(200, json=data)) as sdk:
        assert sdk.organization_refund_budget(admin_token="operator").monthly.remaining == Decimal(0)


@pytest.mark.parametrize("change", [
    {"spent": 40.01}, {"reserved": "-1"}, {"limit": "Infinity"}, {"spent": "0.001"},
    {"remaining": "59.99"}, {"remaining": None}, {"limit": None}, {"credential": "private"},
    {"resets_at": "2026-12-31T23:00:00Z"}, {"resets_at": "2027-01-01T00:00:00"},
])
def test_bad_period_rejected_without_raw_response(change):
    data = {**AGENT, "daily": {**DAILY, **change}}
    with client(lambda _: httpx.Response(200, json=data)) as sdk:
        with pytest.raises(VerityGridError, match="^Invalid agent refund budget$"):
            sdk.agent_refund_budget(admin_token="operator")


@pytest.mark.parametrize("change", [
    {"version": True}, {"version": 0}, {"as_of": None}, {"daily": []},
    {"monthly": {**MONTHLY, "spent": "0"}}, {"monthly": {**MONTHLY, "reserved": "0"}},
])
def test_inconsistent_shared_snapshot_is_rejected(change):
    with client(lambda _: httpx.Response(200, json={**SHARED, **change})) as sdk:
        with pytest.raises(VerityGridError, match="^Invalid organization refund budget$"):
            sdk.organization_refund_budget(admin_token="operator")


@pytest.mark.parametrize("method", ["agent_refund_budget", "organization_refund_budget"])
def test_no_fallback_to_agent_key(method):
    calls = []

    def reject(request):
        calls.append(request.headers["Authorization"])
        return httpx.Response(401, json={"detail": "private"})

    with client(reject) as sdk:
        read = getattr(sdk, method)
        with pytest.raises(ValueError):
            read(admin_token=" ")
        with pytest.raises(VerityGridError) as error:
            read(admin_token="reviewer")
        assert error.value.status_code == 401 and "private" not in str(error.value)
    assert calls == ["Bearer reviewer"]
