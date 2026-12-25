from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest

from veritygrid import ActivityDay, OrganizationOverview, VerityGrid, VerityGridError


def snapshot(days=7):
    period = {"spent": "3.25", "reserved": "0", "limit": None, "remaining": None}
    budget = {
        "as_of": "2026-12-31T19:15:00-05:00", "version": 3,
        "daily": dict(period, resets_at="2027-01-02T00:00:00Z"),
        "monthly": dict(period, resets_at="2027-02-01T00:00:00Z"),
    }
    activity = [
        {"date": (date(2027, 1, 1) - timedelta(days=i)).isoformat(), "allowed": i, "blocked": 0, "review": 2}
        for i in reversed(range(days))
    ]
    return dict(activity=activity, active_agents=3, pending_approvals=1, execution_paused=False, budget=budget)


def client(handler):
    return VerityGrid("agent-key", organization_id="demo org", agent_id="agent", session_id="session",
                      transport=httpx.MockTransport(handler))


@pytest.mark.parametrize("days", [7, 30])
def test_overview_uses_admin_and_gateway_utc_date(days):
    def respond(request):
        assert request.method == "GET" and not request.content
        assert request.url.raw_path == f"/api/v1/organizations/demo%20org/overview?days={days}".encode()
        assert request.headers["Authorization"] == "Bearer admin"
        return httpx.Response(200, json=snapshot(days))

    with client(respond) as sdk:
        result = sdk.organization_overview(admin_token="admin", **({} if days == 7 else {"days": days}))
    assert isinstance(result, OrganizationOverview)
    assert len(result.activity) == days and result.activity[0].allowed == days - 1
    assert result.activity[-1] == ActivityDay(date(2027, 1, 1), 0, 0, 2)
    assert result.active_agents == 3 and result.pending_approvals == 1 and not result.execution_paused
    assert result.budget.daily.spent == Decimal("3.25")


@pytest.mark.parametrize("options", [{"days": 1}, {"days": 7.0}, {"days": "30"}, {"admin_token": " "}])
def test_invalid_overview_request_never_sent(options):
    with client(lambda _: pytest.fail("Unexpected request")) as sdk, pytest.raises(ValueError):
        sdk.organization_overview(**{"admin_token": "admin", **options})


@pytest.mark.parametrize("change", [
    {"active_agents": -1}, {"pending_approvals": True}, {"execution_paused": 0},
    {"activity": []}, {"activity": snapshot(30)["activity"]}, {"budget": {}}, {"extra": "private"},
])
def test_invalid_overview(change):
    with client(lambda _: httpx.Response(200, json={**snapshot(), **change})) as sdk:
        with pytest.raises(VerityGridError, match="^Invalid organization overview$"):
            sdk.organization_overview(admin_token="admin")


@pytest.mark.parametrize("change", [
    {"date": "2027-01-01"}, {"date": "2026-12-30"}, {"allowed": "1"}, {"review": False}, {"blocked": -1},
])
def test_invalid_day_rejects_entire_window(change):
    data = snapshot()
    data["activity"][-2].update(change)
    with client(lambda _: httpx.Response(200, json=data)) as sdk:
        with pytest.raises(VerityGridError, match="^Invalid organization overview$"):
            sdk.organization_overview(admin_token="admin")


def test_overview_denial_is_not_retried():
    calls = []

    def deny(request):
        calls.append(request.headers.get("Authorization"))
        return httpx.Response(401)

    with client(deny) as sdk, pytest.raises(VerityGridError) as error:
        sdk.organization_overview(admin_token="admin")
    assert error.value.status_code == 401 and calls == ["Bearer admin"]
