import json
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest

from veritygrid import AgentSummary, CredentialStatus, SimulationResult, VerityGrid, VerityGridError


def client(handler):
    return VerityGrid(
        "demo-approval-key-123456",
        organization_id="demo-org",
        agent_id="agent-approval",
        session_id="sdk-test",
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.parametrize("invalid", [
    {"order_id": "ORDER-１２"}, {"order_id": "ORDER-1234567890123"}, {"tool_version": "2"},
    {"idempotency_key": " "}, {"idempotency_key": "x" * 201},
])
def test_invalid_order_read_fails_before_dispatch(invalid):
    args = {"order_id": "ORDER-1024", "idempotency_key": "read"}
    with client(lambda request: pytest.fail("Unexpected request")) as gateway, pytest.raises(ValueError):
        gateway.get_order_status(**{**args, **invalid})


@pytest.mark.parametrize("changes", [
    {"execution_id": "invalid"}, {"execution_status": "FAILED"},
    {"execution": {"status": "SUCCEEDED", "order_status": "unknown"}},
    {"execution": {"status": "SUCCEEDED", "order_status": "shipped", "customer": "private"}},
    {"execution": {"status": "FAILED", "order_status": "processing"}},
    {"decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["UNAUTHORIZED_RESOURCE"]},
    {"decision": "REQUIRE_APPROVAL", "approval_id": "private"},
])
def test_unexpected_order_evidence_is_rejected(changes):
    response = {
        "decision": "ALLOW", "execution_status": "SUCCEEDED", "execution_id": str(uuid4()),
        "execution": {"status": "SUCCEEDED", "order_status": "shipped"}, **changes,
    }
    with client(lambda request: httpx.Response(200, json=response)) as gateway:
        with pytest.raises(VerityGridError, match="^Invalid order status response$"):
            gateway.get_order_status(order_id="ORDER-1024", idempotency_key="read")


@pytest.mark.parametrize("response", [
    {"decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED", "approval_id": ""},
    {"decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED", "approval_id": "review", "order_status": "shipped"},
    {"decision": "ALLOW", "execution_status": "SUCCEEDED"},
    {"decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["DENIED"], "approval_id": "review"},
])
def test_order_review_rejects_unexpected_evidence(response):
    with client(lambda request: httpx.Response(200, json=response)) as gateway:
        with pytest.raises(VerityGridError):
            gateway.request_order_status_approval(order_id="ORDER-1024", idempotency_key="read")


SIMULATION = {
    "mode": "SIMULATION", "decision": "ALLOW", "reason_codes": ["POLICY_ALLOW"],
    "explanation": "Permitted", "policy_version": "v2", "tool_version": "1", "side_effect": "financial",
}


@pytest.mark.parametrize("response", [
    SIMULATION,
    {**SIMULATION, "decision": "BLOCK", "reason_codes": ["ORGANIZATION_PAUSED"], "explanation": "Paused",
     "tool_version": None, "side_effect": None, "policy_version": "none"},
])
def test_simulation_is_distinct_from_execution_and_advisory_records(response):
    def gateway(request):
        assert request.url.path == "/api/v1/simulate"
        assert request.headers["Authorization"] == "Bearer demo-approval-key-123456"
        assert json.loads(request.content) == {
            "organization_id": "demo-org", "agent_id": "agent-approval", "session_id": "sdk-test",
            "tool_name": "issue_refund", "parameters": {"order_id": "ORDER-1024", "amount": "10.00"},
        }
        return httpx.Response(200, json=response)

    with client(gateway) as sdk:
        result = sdk.simulate(tool="issue_refund", tool_version="1",
                              parameters={"order_id": "ORDER-1024", "amount": "10.00"})
        assert result == SimulationResult(**response)
        assert not hasattr(result, "execution_status") and not hasattr(result, "approval_id")


@pytest.mark.parametrize("changes", [
    {"mode": "POLICY_PREVIEW"}, {"execution_id": "unexpected"}, {"approval_id": "unexpected"},
    {"tool_version": "2"}, {"tool_version": 1}, {"side_effect": "read_only"},
    {"tool_version": None, "side_effect": None}, {"reason_codes": []}, {"reason_codes": [None]},
    {"decision": "UNKNOWN"}, {"policy_version": None},
])
def test_simulation_rejects_incompatible_responses(changes):
    with client(lambda _: httpx.Response(200, json={**SIMULATION, **changes})) as sdk:
        with pytest.raises(VerityGridError):
            sdk.simulate(tool="issue_refund", parameters={})


def test_order_status_simulation_rejects_a_financial_response():
    with client(lambda _: httpx.Response(200, json=SIMULATION)) as sdk:
        with pytest.raises(VerityGridError, match="contract"):
            sdk.simulate(tool="get_order_status", parameters={"order_id": "ORDER-1024"})


def test_simulation_rejects_unsupported_contracts_before_transport():
    with client(lambda _: pytest.fail("Unexpected request")) as sdk:
        for tool, version in [("other", "1"), ("issue_refund", "2"), ("issue_refund", 1)]:
            with pytest.raises(ValueError):
                sdk.simulate(tool=tool, tool_version=version, parameters={})


def test_approval_retry_preserves_action_and_idempotency_key():
    requests = []

    def gateway(request):
        assert request.url.path == "/api/v1/execute"
        payload = json.loads(request.content)
        requests.append(payload)
        if payload["approval_id"] is None:
            return httpx.Response(200, json={
                "decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED", "approval_id": "review-1",
            })
        return httpx.Response(200, json={"decision": "ALLOW", "execution_status": "SUCCEEDED"})

    action = {
        "tool": "issue_refund",
        "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
        "idempotency_key": "refund-1024",
    }
    with client(gateway) as sdk:
        pending = sdk.execute(**action)
        assert pending.decision == "REQUIRE_APPROVAL"
        assert sdk.execute(**action, approval_id=pending.approval_id).execution_status == "SUCCEEDED"

    assert requests[1] == {**requests[0], "approval_id": "review-1"}
    assert requests[0]["idempotency_key"] == "refund-1024"
    assert requests[0]["agent_id"] == "agent-approval"


@pytest.mark.parametrize("response", [
    SIMULATION, {"decision": "ALLOW"}, {"decision": "BLOCK", "execution_status": "SUCCEEDED"},
    {"decision": "ALLOW", "execution_status": "PENDING", "execution_id": "private"},
    {"decision": "ALLOW", "execution_status": "SUCCEEDED", "approval_id": "private"},
    {"decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED", "approval_id": " "},
    {"decision": "BLOCK", "execution_status": "BLOCKED", "execution": {"status": "SUCCEEDED"}},
])
def test_refund_execution_rejects_mixed_evidence(response):
    with client(lambda _: httpx.Response(200, json=response)) as sdk, pytest.raises(VerityGridError) as error:
        sdk.execute(tool="issue_refund", parameters={"order_id": "ORDER-1", "amount": "5"}, idempotency_key="key")
    assert "private" not in str(error.value)


@pytest.mark.parametrize("response", [SIMULATION, {"decision": "ALLOW", "execution_status": "SUCCEEDED"},
                                     {"decision": "REQUIRE_APPROVAL", "approval_id": "private"}])
def test_verification_rejects_simulation_or_execution_evidence(response):
    with client(lambda _: httpx.Response(200, json=response)) as sdk, pytest.raises(VerityGridError):
        sdk.verify(tool="issue_refund", parameters={"order_id": "ORDER-1", "amount": "5"})


@pytest.mark.parametrize("method", ["verify", "shadow"])
def test_verify_calls_advisory_route_with_bearer_credential(method):
    def gateway(request):
        assert request.url.path == "/api/v1/verify"
        assert request.headers["Authorization"] == "Bearer demo-approval-key-123456"
        assert "credential" not in json.loads(request.content)
        return httpx.Response(200, json={"decision": "BLOCK"})

    with client(gateway) as sdk:
        result = getattr(sdk, method)(tool="issue_refund", parameters={})
        assert result.decision == "BLOCK"
        assert result.execution_status is None


def test_task_verification_and_evaluation_use_operator_credentials():
    execution_id = uuid4()
    expected = {"order_id": "ORDER-1024", "amount": "50.00"}
    contract_path = "/api/v1/task-contracts/synthetic-refund/versions/1"

    def gateway(request):
        assert request.headers["Authorization"] == "Bearer operator-test"
        assert dict(request.url.params) == {"organization_id": "demo-org"}
        if request.url.path == contract_path:
            assert request.method == "GET"
            return httpx.Response(200, json={"contract_id": "synthetic-refund", "version": 1})
        assert request.method == "POST"
        if request.url.path == f"{contract_path}/verify":
            assert json.loads(request.content) == {
                "agent_id": "agent-approval",
                "expected_outcome": expected,
                "evidence_reference": {"execution_id": str(execution_id)},
            }
            return httpx.Response(200, json={"status": "NOT_VERIFIED", "reason_code": "OUTCOME_MISMATCH"})
        assert request.url.path == "/api/v1/evaluations/synthetic-refund"
        assert request.content == b""
        return httpx.Response(200, json={"total": 50, "passed": 50, "failed": 0})

    with client(gateway) as sdk:
        contract = {"admin_token": "operator-test", "contract_id": "synthetic-refund", "version": 1}
        assert sdk.get_task_contract(**contract)["version"] == 1
        result = sdk.verify_task(**contract, expected_outcome=expected, execution_id=execution_id)
        assert result == {"status": "NOT_VERIFIED", "reason_code": "OUTCOME_MISMATCH"}
        assert sdk.run_evaluation(admin_token="operator-test")["passed"] == 50


def test_timeout_is_explicit_and_no_automatic_retry_occurs():
    calls = []

    def gateway(request):
        calls.append(request)
        raise httpx.ReadTimeout("timed out")

    with client(gateway) as sdk:
        with pytest.raises(VerityGridError, match="Could not confirm"):
            sdk.execute(tool="issue_refund", parameters={}, idempotency_key="original-key")
    assert len(calls) == 1


def test_http_error_preserves_status_without_echoing_response():
    with client(lambda _: httpx.Response(401, text="sensitive error detail")) as sdk:
        with pytest.raises(VerityGridError) as error:
            sdk.verify(tool="issue_refund", parameters={})
    assert error.value.status_code == 401
    assert "sensitive error detail" not in str(error.value)


CHECKED = "2026-12-02T12:00:00Z"
ACTIVE = {"status": "ACTIVE", "scopes": ["simulate"], "checked_at": CHECKED,
          "expires_at": "2026-12-02T08:00:00-05:00"}


AGENT = {"id": "other-agent", "organization_id": "demo-org", "name": "Reader",
         "active": True, "disabled_at": None}


@pytest.mark.parametrize("status", ["expired", "expiring", "legacy"])
def test_list_agents_sends_filter_and_page_with_admin_token_only(status):
    def respond(request):
        assert request.method == "GET" and request.url.path == "/api/v1/agents"
        assert request.headers["Authorization"] == "Bearer operator-test" and not request.content
        assert dict(request.url.params) == {
            "organization_id": "demo-org", "limit": "1", "offset": "10", "credential_status": status,
        }
        return httpx.Response(200, json=[AGENT])

    with client(respond) as sdk:
        assert sdk.list_agents(admin_token="operator-test", credential_status=status, limit=1, offset=10) == [
            AgentSummary("other-agent", "demo-org", "Reader", True, None),
        ]


def test_unfiltered_agent_pages_include_disabled_agents():
    def respond(request):
        assert "credential_status" not in request.url.params
        rows = [{**AGENT, "active": False, "disabled_at": "2026-12-02T12:00:00"}]
        return httpx.Response(200, json=rows if request.url.params["offset"] == "0" else [])

    with client(respond) as sdk:
        agent, = sdk.list_agents(admin_token="operator-test")
        assert not agent.active and agent.disabled_at == datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        assert sdk.list_agents(admin_token="operator-test", offset=1) == []


@pytest.mark.parametrize("options", [
    {"admin_token": " "}, {"credential_status": "all"}, {"limit": 0}, {"limit": 101},
    {"limit": True}, {"offset": -1}, {"offset": 0.5},
])
def test_invalid_agent_filters_fail_before_dispatch(options):
    with client(lambda request: pytest.fail("Unexpected request")) as sdk, pytest.raises(ValueError):
        sdk.list_agents(**{"admin_token": "operator-test", **options})


@pytest.mark.parametrize("rows", [
    {}, [None], [AGENT, AGENT], [AGENT, {**AGENT, "organization_id": "other-org", "id": "another"}],
    [{**AGENT, "credential": "private"}], [{**AGENT, "active": False}], [{**AGENT, "active": 1}],
    [{**AGENT, "disabled_at": CHECKED}], [{**AGENT, "id": ""}],
])
def test_invalid_filtered_page_is_rejected_as_a_whole(rows):
    with client(lambda request: httpx.Response(200, json=rows)) as sdk, pytest.raises(VerityGridError):
        sdk.list_agents(admin_token="operator-test", credential_status="expired")


def test_selected_agent_status_keeps_original_agent_binding():
    paths = []

    def respond(request):
        assert dict(request.url.params) == {"organization_id": "demo-org"}
        assert request.headers["Authorization"] == "Bearer operator-test"
        paths.append(request.url.path)
        return httpx.Response(200, json=ACTIVE)

    with client(respond) as sdk:
        for invalid in ("", " ", "..", "a/b"):
            with pytest.raises(ValueError):
                sdk.credential_status(admin_token="operator-test", agent_id=invalid)
        sdk.credential_status(admin_token="operator-test", agent_id=AGENT["id"])
        sdk.credential_status(admin_token="operator-test")
    assert paths == ["/api/v1/agents/other-agent/credential-status",
                     "/api/v1/agents/agent-approval/credential-status"]


def test_credential_status_uses_admin_only_and_rechecks_each_time():
    responses = iter([ACTIVE, {**ACTIVE, "status": "EXPIRED", "checked_at": "2026-12-02T13:00:00Z"}])

    def respond(request):
        assert request.method == "GET" and not request.content
        assert request.url.path == "/api/v1/agents/agent-approval/credential-status"
        assert dict(request.url.params) == {"organization_id": "demo-org"}
        assert request.headers["Authorization"] == "Bearer operator-test"
        return httpx.Response(200, json=next(responses))

    with client(respond) as sdk:
        active = sdk.credential_status(admin_token="operator-test")
        assert active == CredentialStatus("ACTIVE", ("simulate",), datetime(2026, 12, 2, 13, tzinfo=timezone.utc),
                                          datetime(2026, 12, 2, 12, tzinfo=timezone.utc))
        assert active.expires_at.tzinfo == timezone.utc
        assert sdk.credential_status(admin_token="operator-test").status == "EXPIRED"


@pytest.mark.parametrize("status", ["LEGACY", "DISABLED"])
def test_credential_status_handles_agents_without_grants(status):
    response = {"status": status, "checked_at": CHECKED, "scopes": None, "expires_at": None}
    with client(lambda request: httpx.Response(200, json=response)) as sdk:
        result = sdk.credential_status(admin_token="operator-test")
        assert result.status == status and result.scopes is None and result.expires_at is None


def test_disabled_credential_can_retain_expired_grant():
    result = CredentialStatus.from_response({**ACTIVE, "status": "DISABLED", "expires_at": CHECKED})
    assert result.status == "DISABLED" and result.scopes == ("simulate",)


@pytest.mark.parametrize("change", [
    {"status": "UNKNOWN"}, {"status": "LEGACY"}, {"status": "EXPIRED"}, {"expires_at": CHECKED},
    {"expires_at": None}, {"scopes": None}, {"scopes": []}, {"scopes": ["admin"]},
    {"scopes": ["verify", "verify"]}, {"scopes": [{}]}, {"checked_at": "2026-12-02T12:00:00"},
    {"checked_at": 0}, {"expires_at": "invalid"}, {"credential": "private"},
])
def test_credential_status_rejects_inconsistent_or_unexpected_metadata(change):
    with client(lambda request: httpx.Response(200, json={**ACTIVE, **change})) as sdk:
        with pytest.raises(VerityGridError, match="^Invalid credential status response$"):
            sdk.credential_status(admin_token="operator-test")


def test_credential_status_does_not_fall_back_to_agent_credentials():
    calls = []

    def denied(request):
        calls.append(request.headers["Authorization"])
        return httpx.Response(401, json={"detail": "private"})

    with client(denied) as sdk:
        with pytest.raises(ValueError):
            sdk.credential_status(admin_token=" ")
        with pytest.raises(VerityGridError, match="^Gateway rejected the HTTP request$") as error:
            sdk.credential_status(admin_token="denied")
        assert error.value.status_code == 401
        assert calls == ["Bearer denied"]


def test_audit_pagination_uses_operator_credential():
    def gateway(request):
        assert request.method == "GET"
        assert request.url.path == "/api/v1/audit/records"
        assert dict(request.url.params) == {
            "organization_id": "demo-org", "after_sequence": "7", "limit": "1",
        }
        assert request.headers["Authorization"] == "Bearer operator-test"
        return httpx.Response(200, json=[{"sequence": 8}])

    with client(gateway) as sdk:
        assert sdk.audit_records(admin_token="operator-test", after_sequence=7, limit=1) == [{"sequence": 8}]
