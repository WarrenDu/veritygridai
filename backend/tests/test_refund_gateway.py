from contextlib import contextmanager
from os import getenv
from pathlib import Path
from sqlite3 import connect
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest

from sqlalchemy.orm import sessionmaker
from app import db
from app.downstream import Idempotency
from app.tool_registry import REFUND_V1
from app.environment import SyntheticRefundEnvironment
import app.main as main_module


REVIEWER = {"Authorization": "Bearer " + "reviewer-fixture-token-123456789012"}
ADMIN = {"Authorization": "Bearer " + "admin-fixture-token-123456789012345"}


@pytest.fixture(autouse=True)
def reset_demo_state(gateway_database, monkeypatch):
    engine = gateway_database
    monkeypatch.setattr(main_module, "engine", engine)
    monkeypatch.setattr(main_module, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(db, "SessionLocal", main_module.SessionLocal)
    monkeypatch.setattr(main_module, "_environment", SyntheticRefundEnvironment())
    monkeypatch.delenv("VERITYGRID_OPERATOR_IDENTITIES", raising=False)
    monkeypatch.delenv("VERITYGRID_SANDBOX_TOKEN", raising=False)
    monkeypatch.delenv("VERITYGRID_SANDBOX_LEDGER_ID", raising=False)
    monkeypatch.delenv("VERITYGRID_STRIPE_TEST_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("VERITYGRID_DEMO_REVIEWER_TOKEN", REVIEWER["Authorization"].split()[1])
    monkeypatch.setenv("VERITYGRID_DEMO_ADMIN_TOKEN", ADMIN["Authorization"].split()[1])


def client() -> TestClient:
    return TestClient(main_module.app)


def test_deployment_operators_are_tenant_scoped_and_audited(monkeypatch):
    import json
    from datetime import timedelta
    from hashlib import sha256

    from app.models import ApprovalRequest, utcnow

    admin_token = "deployment-admin-fixture-1234567890"
    reviewer_token = "deployment-reviewer-fixture-1234567890"
    identities = [
        {
            "id": identity_id,
            "organization_id": organization_id,
            "role": role,
            "token_sha256": sha256(token.encode()).hexdigest(),
            "expires_at": (utcnow() + timedelta(days=1)).isoformat(),
        }
        for identity_id, organization_id, role, token in (
            ("deploy-admin", "deploy-org", "ADMIN", admin_token),
            ("deploy-reviewer", "deploy-org", "REVIEWER", reviewer_token),
            ("other-admin", "other-org", "ADMIN", "other-admin-fixture-token-1234567890"),
        )
    ]
    monkeypatch.setenv("VERITYGRID_OPERATOR_IDENTITIES", json.dumps(identities))
    admin = {"Authorization": f"Bearer {admin_token}"}
    reviewer = {"Authorization": f"Bearer {reviewer_token}"}
    agents = "/api/v1/agents?organization_id=deploy-org"

    with client() as test_client:
        assert test_client.get(agents, headers=admin).json() == []
        assert test_client.get(agents, headers=reviewer).status_code == 401
        assert test_client.get("/api/v1/agents?organization_id=other-org", headers=admin).status_code == 401
        assert test_client.get("/api/v1/agents?organization_id=demo-org", headers=ADMIN).status_code == 401
        registration = test_client.post("/api/v1/agents", headers=admin, json={
            "organization_id": "deploy-org", "name": "Deployment agent", "credential": "test-agent-credential-12345",
        })
        assert registration.status_code == 200
        with db.SessionLocal.begin() as session:
            approval = ApprovalRequest(
                organization_id="deploy-org", agent_id=registration.json()["id"], session_id="deploy-session",
                tool_name="issue_refund", action_parameters={}, action_fingerprint="a" * 64,
                policy_version="deploy-policy", expires_at=utcnow() + timedelta(minutes=5),
            )
            session.add(approval)
            session.flush()
            path = f"/api/v1/approvals/{approval.id}/approve?organization_id=deploy-org"
        assert test_client.post(path, headers=admin).status_code == 401
        assert test_client.post(path, headers=reviewer).json()["status"] == "APPROVED"
        audit = test_client.get("/api/v1/audit/records?organization_id=deploy-org", headers=admin)
        assert [item["payload"]["operator_id"] for item in audit.json()] == ["deploy-admin", "deploy-reviewer"]
        assert admin_token not in audit.text and reviewer_token not in audit.text
        assert test_client.get("/api/v1/audit/verify?organization_id=deploy-org", headers=admin).json()["valid"]


def test_deployment_startup_rejects_active_public_demo_credentials(monkeypatch):
    monkeypatch.delenv("VERITYGRID_OPERATOR_IDENTITIES", raising=False)
    with client():
        pass
    monkeypatch.setenv("VERITYGRID_OPERATOR_IDENTITIES", "[]")
    with pytest.raises(RuntimeError, match="active public demo credentials"):
        with client():
            pytest.fail("Deployment startup should refuse active public demo credentials")


@pytest.mark.parametrize(("name", "version"), [("other_tool", "1"), ("issue_refund", "2")])
def test_unknown_contract_blocks_preview_verification_and_execution(monkeypatch, name, version):
    from app.models import ApprovalRequest, ExecutionRecord, Policy, RegisteredTool, VerificationDecision

    monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Unexpected dispatch"))
    with client() as api:
        with db.SessionLocal.begin() as session:
            tool = session.query(RegisteredTool).filter_by(organization_id="demo-org", name="issue_refund").one()
            tool.name, tool.version = name, version
            policy = session.query(Policy).filter_by(agent_id="agent-permitted").one()
            policy.rules = rules = {**policy.rules, "allow_tools": [name]}
        payload = refund_payload(tool_name=name, amount="150.00")
        preview = api.post("/api/v1/agents/agent-permitted/policies/preview?organization_id=demo-org",
                           headers=ADMIN, json={"tool": name, "parameters": payload["parameters"], "rules": rules})
        auth = {"Authorization": "Bearer " + payload["credential"]}
        request = {k: v for k, v in payload.items() if k not in ("credential", "idempotency_key")}
        simulate = api.post("/api/v1/simulate", headers=auth, json=request)
        verify = api.post("/api/v1/verify", headers=auth, json=request)
        execute = api.post("/api/v1/execute", json=payload)
        for response in (preview, simulate, verify, execute):
            assert response.status_code == 200
            assert response.json()["reason_codes"] == ["UNREGISTERED_TOOL"]
        assert execute.json()["execution_status"] == "BLOCKED"
        with db.SessionLocal() as session:
            assert session.query(ApprovalRequest).count() == session.query(ExecutionRecord).count() == 0
            decisions = session.query(VerificationDecision).all()
            assert len(decisions) == 2
            assert all(row.decision == "BLOCK" and row.action_parameters == {} for row in decisions)


@pytest.mark.parametrize("invalid", [
    {"order_id": ["ORDER-1024"]}, {"amount": True}, {"amount": "1e2"},
    {"tool_version": "1"}, {"side_effect": "read_only"}, {"adapter": "other"},
])
def test_invalid_refund_inputs_leave_no_intent_or_authority(monkeypatch, invalid):
    from app.models import ApprovalRequest, DownstreamRefund, ExecutionIntent, ExecutionRecord, VerificationDecision

    monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Unexpected dispatch"))
    action = refund_payload(agent="approval", amount="150.00")
    action["parameters"].update(invalid)
    auth = {"Authorization": "Bearer " + action["credential"]}
    request = {k: v for k, v in action.items() if k not in ("credential", "idempotency_key")}
    with client() as api:
        simulated = api.post("/api/v1/simulate", headers=auth, json=request).json()
        verified = api.post("/api/v1/verify", headers=auth, json=request).json()
        executed = api.post("/api/v1/execute", json=action).json()
        assert simulated["decision"] == verified["decision"] == executed["decision"] == "BLOCK"
        assert simulated["reason_codes"] == verified["reason_codes"] == executed["reason_codes"]
        assert executed["reason_codes"] in (["INVALID_PARAMETERS"], ["INVALID_AMOUNT"])
        with db.SessionLocal() as session:
            for model in (ApprovalRequest, DownstreamRefund, ExecutionIntent, ExecutionRecord):
                assert session.query(model).count() == 0
            decisions = session.query(VerificationDecision).all()
            assert len(decisions) == 2 and all(row.action_parameters == {} for row in decisions)


@pytest.mark.parametrize(("overrides", "parameters", "decision", "reason"), [
    ({}, {"order_id": "ORDER-1024"}, "ALLOW", "POLICY_ALLOW"),
    ({"allow_tools": ["issue_refund"]}, {"order_id": "ORDER-1024"}, "BLOCK", "UNAUTHORIZED_TOOL"),
    ({"deny_orders": ["ORDER-1024"]}, {"order_id": "ORDER-1024"}, "BLOCK", "EXPLICIT_RESOURCE_DENY"),
    ({"deny_orders": ["ORDER-1024"], "tool_order_scopes": {"get_order_status": {"allow_orders": ["ORDER-1024"]}}},
     {"order_id": "ORDER-1024"}, "BLOCK", "EXPLICIT_RESOURCE_DENY"),
    ({"tool_order_scopes": {"get_order_status": {"allow_orders": ["ORDER-2000"]}}},
     {"order_id": "ORDER-2000"}, "BLOCK", "UNAUTHORIZED_RESOURCE"),
    ({}, {"order_id": "ORDER-2000"}, "BLOCK", "UNAUTHORIZED_RESOURCE"),
    ({}, {"order_id": "ORDER-1024", "amount": "1"}, "BLOCK", "INVALID_PARAMETERS"),
    ({}, {"order_id": 1024}, "BLOCK", "INVALID_PARAMETERS"),
    ({"effect_rules": {"read_only": "BLOCK"}}, {"order_id": "ORDER-1024"}, "BLOCK", "EXPLICIT_EFFECT_DENY"),
    ({"effect_rules": {"read_only": "REQUIRE_APPROVAL"}}, {"order_id": "ORDER-1024"},
     "REQUIRE_APPROVAL", "EFFECT_APPROVAL_REQUIRED"),
])
def test_order_status_without_adapter_is_advisory_only(monkeypatch, overrides, parameters, decision, reason):
    from app.models import ApprovalRequest, DownstreamRefund, ExecutionIntent, ExecutionRecord, RegisteredTool

    monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Unexpected dispatch"))
    tool = "get_order_status"
    rules = {
        "allow_tools": [tool], "deny_tools": [], "allow_orders": ["ORDER-1024"],
        "daily_limit": "100", "approval_threshold": "0", "effect_rules": {"financial": "BLOCK"}, **overrides,
    }
    tenant = {"organization_id": "demo-org"}
    path = "/api/v1/agents/agent-permitted/policies"
    action = refund_payload(tool_name=tool, parameters=parameters)
    auth = {"Authorization": "Bearer " + action["credential"]}
    request = {k: v for k, v in action.items() if k not in ("credential", "idempotency_key")}
    with client() as api:
        assert api.post(path, params=tenant, headers=ADMIN, json={"version": "read-v1", "rules": rules}).status_code == 201
        assert api.post("/api/v1/simulate", headers=auth, json=request).json()["reason_codes"] == ["UNREGISTERED_TOOL"]
        with db.SessionLocal.begin() as session:
            session.add(RegisteredTool(organization_id="demo-org", name=tool, version="1"))
        preview = api.post(path + "/preview", params=tenant, headers=ADMIN, json={
            "tool": tool, "parameters": parameters, "rules": rules,
        }).json()
        simulated = api.post("/api/v1/simulate", headers=auth, json=request).json()
        assert (simulated["tool_version"], simulated["side_effect"]) == ("1", "read_only")
        verified = api.post("/api/v1/verify", headers=auth, json=request).json()
        for result in (preview, simulated, verified):
            assert result["decision"] == decision and result["reason_codes"] == [reason]
            assert not {"approval_id", "execution_id", "execution", "customer_id"} & result.keys()
        for payload in (action, {**action, "approval_id": "unrelated"}):
            blocked = api.post("/api/v1/execute", json=payload).json()
            assert blocked["execution_status"] == "BLOCKED"
            assert blocked["reason_codes"] == ([reason] if decision == "BLOCK" else ["UNSUPPORTED_TOOL"])
        with db.SessionLocal() as session:
            for model in (ApprovalRequest, DownstreamRefund, ExecutionIntent, ExecutionRecord):
                assert session.query(model).count() == 0
        records = api.get("/api/v1/audit/records", params=tenant, headers=ADMIN).json()
        checks = [row["payload"] for row in records if row["payload"]["event"] == "verification"]
        assert [row["decision"] for row in checks] == [decision, "BLOCK", "BLOCK"]
        assert all(row["side_effect"] == "read_only" and row["tool_version"] == "1" for row in checks)


@pytest.fixture
def order_reader(monkeypatch):
    from app.environment import SyntheticOrderStatus
    from app.models import RegisteredTool

    adapter = SyntheticOrderStatus()
    monkeypatch.setattr(main_module.app.state, "synthetic_order_status", adapter, raising=False)
    monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Unexpected refund"))
    action = refund_payload(tool_name="get_order_status", parameters={"order_id": "ORDER-1024"})
    with client() as api:
        with db.SessionLocal.begin() as session:
            session.add(RegisteredTool(organization_id="demo-org", name="get_order_status"))
        rules = {"allow_tools": ["get_order_status"], "deny_tools": [], "daily_limit": "100",
                 "approval_threshold": "0", "allow_orders": ["ORDER-1024", "ORDER-2000", "ORDER-999"]}
        path = "/api/v1/agents/agent-permitted/policies?organization_id=demo-org"
        assert api.post(path, headers=ADMIN, json={"version": "reader", "rules": rules}).status_code == 201
        yield api, adapter, action


def test_tool_order_scopes_allow_read_and_block_refund_for_same_order(order_reader):
    api, _, read = order_reader
    path = "/api/v1/agents/agent-permitted/policies"
    tenant = {"organization_id": "demo-org"}
    rules = {
        "allow_tools": ["issue_refund", "get_order_status"], "deny_tools": [],
        "daily_limit": "200", "approval_threshold": "100", "allow_orders": ["ORDER-1024", "ORDER-2000"],
        "tool_order_scopes": {
            "issue_refund": {"allow_orders": ["ORDER-2000"]},
            "get_order_status": {"deny_orders": ["ORDER-2000"]},
        },
    }
    for scopes in ({"issue_refnd": {}}, {"issue_refund": {"allow_orders": ["ORDER-*"]}},
                   {"get_order_status": {"allow_tools": ["issue_refund"]}}):
        invalid = {**rules, "tool_order_scopes": scopes}
        assert api.post(path, params=tenant, headers=ADMIN, json={
            "version": "scoped", "rules": invalid,
        }).status_code == 422
    published = api.post(path, params=tenant, headers=ADMIN, json={"version": "scoped", "rules": rules})
    assert published.status_code == 201
    assert published.json()["rules"]["tool_order_scopes"]["issue_refund"]["allow_orders"] == ["ORDER-2000"]
    refund = refund_payload(amount="5.00", idempotency_key="refund-scoped")
    auth = {"Authorization": "Bearer " + refund["credential"]}
    preview = api.post(path + "/preview", params=tenant, headers=ADMIN, json={
        "tool": "issue_refund", "parameters": refund["parameters"], "rules": rules,
    }).json()
    assert preview["reason_codes"] == ["UNAUTHORIZED_RESOURCE"]
    for endpoint in ("simulate", "verify", "execute"):
        result = api.post(f"/api/v1/{endpoint}", headers=auth, json=refund).json()
        assert result["decision"] == "BLOCK" and result["reason_codes"] == ["UNAUTHORIZED_RESOURCE"]
    assert api.post("/api/v1/execute", json=read).json()["execution"]["order_status"] == "shipped"
    denied = {**read, "parameters": {"order_id": "ORDER-2000"}, "idempotency_key": "read-denied"}
    assert api.post("/api/v1/execute", json=denied).json()["reason_codes"] == ["EXPLICIT_RESOURCE_DENY"]


def test_order_status_read_and_retry_are_minimal_and_audited(order_reader):
    from decimal import Decimal
    from app.models import ApprovalRequest, DownstreamRefund, ExecutionRecord

    api, _, action = order_reader
    first = api.post("/api/v1/execute", json=action).json()
    assert first["execution_status"] == "SUCCEEDED"
    assert first["execution"] == {"status": "SUCCEEDED", "order_status": "shipped"}
    assert api.post("/api/v1/execute", json=action).json() == first
    for changes in ({"session_id": "another"}, {"parameters": {"order_id": "ORDER-2000"}}):
        conflict = api.post("/api/v1/execute", json={**action, **changes}).json()
        assert conflict["reason_codes"] == ["IDEMPOTENCY_CONFLICT"]
    assert api.post("/api/v1/execute", json=refund_payload()).json()["reason_codes"] == ["IDEMPOTENCY_CONFLICT"]
    with db.SessionLocal() as session:
        assert session.query(ExecutionRecord).one().id == first["execution_id"]
        assert session.query(ApprovalRequest).count() == session.query(DownstreamRefund).count() == 0
    budget = api.get("/api/v1/agents/agent-permitted/budget?organization_id=demo-org", headers=ADMIN).json()
    assert Decimal(budget["daily"]["spent"]) == Decimal(budget["daily"]["reserved"]) == 0
    audit = api.get("/api/v1/audit/records?organization_id=demo-org", headers=ADMIN)
    for private in ("shipped", "ORDER-1024", action["credential"], action["idempotency_key"], action["session_id"]):
        assert private not in audit.text
    linked = [row["payload"]["event"] for row in audit.json() if row["payload"].get("execution_id") == first["execution_id"]]
    assert linked == ["tool_executed", "order_status_retried"]
    assert api.get("/api/v1/audit/verify?organization_id=demo-org", headers=ADMIN).json()["valid"]


def test_order_status_retry_rechecks_authority_before_lookup(order_reader, monkeypatch):
    api, adapter, action = order_reader
    assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
    monkeypatch.setattr(adapter, "lookup", lambda *_: pytest.fail("Unauthorized lookup"))

    def blocked(reason, **changes):
        response = api.post("/api/v1/execute", json={**action, **changes}).json()
        assert response == {"decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": [reason]}

    blocked("INVALID_CREDENTIAL", credential="invalid-credential")
    blocked("INVALID_APPROVAL", approval_id="foreign")
    blocked("INVALID_PARAMETERS", parameters={"order_id": "ORDER-1024", "amount": "1"})
    change_pause(api, "pause")
    blocked("ORGANIZATION_PAUSED")
    change_pause(api, "resume")
    path = "/api/v1/agents/agent-permitted/policies?organization_id=demo-org"
    for version, overrides, reason in [
        ("restricted", {"allow_orders": []}, "UNAUTHORIZED_RESOURCE"),
        ("scoped", {"tool_order_scopes": {"get_order_status": {"allow_orders": []}}}, "UNAUTHORIZED_RESOURCE"),
        ("review", {"effect_rules": {"read_only": "REQUIRE_APPROVAL"}}, "READ_APPROVAL_UNAVAILABLE"),
        ("revoked", {"deny_tools": ["get_order_status"]}, "EXPLICIT_TOOL_DENY"),
    ]:
        rules = {"allow_tools": ["get_order_status"], "deny_tools": [], "daily_limit": "100",
                 "approval_threshold": "0", **overrides}
        assert api.post(path, headers=ADMIN, json={"version": version, "rules": rules}).status_code == 201
        blocked(reason)
    snapshot = api.get(TOOLS, headers=ADMIN).json()
    tool = next(t for t in snapshot["tools"] if t["name"] == "get_order_status")
    assert api.put(TOOLS, headers=ADMIN, json={
        "registration_id": tool["id"], "expected_version": snapshot["version"], "tool_version": "1",
        "active": False, "reason": "Disable order reads",
    }).status_code == 200
    blocked("UNREGISTERED_TOOL")


@pytest.fixture
def reviewed_order(order_reader):
    api, adapter, action = order_reader
    require_read_review(api)
    return api, adapter, action


def require_read_review(api):
    rules = {"allow_tools": ["get_order_status"], "deny_tools": [], "daily_limit": "100",
             "approval_threshold": "0", "effect_rules": {"read_only": "REQUIRE_APPROVAL"}}
    path = "/api/v1/agents/agent-permitted/policies?organization_id=demo-org"
    assert api.post(path, headers=ADMIN, json={"version": "review", "rules": rules}).status_code == 201


def test_order_status_review_request_never_falls_through_to_ordinary_execution(order_reader, monkeypatch):
    from app.models import ApprovalRequest

    api, adapter, action = order_reader
    monkeypatch.setattr(adapter, "lookup", lambda *_: pytest.fail("Unexpected lookup"))
    request = {**action, "request_read_approval": True}
    assert api.post("/api/v1/execute", json=request).json()["reason_codes"] == ["READ_APPROVAL_NOT_REQUIRED"]
    for invalid in ({**request, "approval_id": "another"}, {**action, "request_read_approval": "true"},
                    refund_payload(request_read_approval=True)):
        assert api.post("/api/v1/execute", json=invalid).status_code == 422
    with db.SessionLocal() as session:
        assert session.query(ApprovalRequest).count() == 0


def test_order_status_approval_is_bound_and_redacted(reviewed_order, monkeypatch):
    from app.models import ApprovalRequest, ExecutionIntent, ExecutionRecord

    api, adapter, action = reviewed_order
    tenant = {"organization_id": "demo-org"}
    request = {**action, "request_read_approval": True}
    with monkeypatch.context() as patch:
        patch.setattr(adapter, "lookup", lambda *_: pytest.fail("Lookup before approval"))
        pending = api.post("/api/v1/execute", json=request).json()
        key = pending["approval_id"]
        assert pending == {"decision": "REQUIRE_APPROVAL", "execution_status": "BLOCKED", "approval_id": key}
        assert api.post("/api/v1/execute", json=request).json() == pending
        with db.SessionLocal() as session:
            assert session.query(ApprovalRequest).count() == 1
            assert session.query(ExecutionRecord).count() == session.query(ExecutionIntent).count() == 0
        path = f"/api/v1/approvals/{key}"
        details = api.get(path, headers=REVIEWER, params=tenant).json()
        assert details["parameters"] == action["parameters"]
        assert (details["tool_name"], details["tool_version"], details["side_effect"]) == (
            "get_order_status", "1", "read_only",
        )
        assert details["approval_reason"] == "EFFECT_APPROVAL_REQUIRED"
        approved = {**action, "approval_id": key}
        assert api.post("/api/v1/execute", json=approved).json()["reason_codes"] == ["INVALID_APPROVAL"]
        assert api.post(path + "/approve", headers=REVIEWER, params=tenant).status_code == 200
        for changes in ({"session_id": "other"}, {"idempotency_key": "other"},
                        {"parameters": {"order_id": "ORDER-2000"}}):
            result = api.post("/api/v1/execute", json={**approved, **changes}).json()
            assert result["reason_codes"] == ["INVALID_APPROVAL"]
    result = api.post("/api/v1/execute", json=approved).json()
    assert result["execution"] == {"status": "SUCCEEDED", "order_status": "shipped"}
    assert api.post("/api/v1/execute", json=approved).json()["reason_codes"] == ["INVALID_APPROVAL"]
    assert api.post("/api/v1/execute", json=request).json()["reason_codes"] == ["IDEMPOTENCY_CONFLICT"]
    events = [r["payload"] for r in api.get("/api/v1/audit/records", headers=ADMIN, params=tenant).json()]
    consumed, = [e for e in events if e["event"] == "approval_consumed"]
    executed, = [e for e in events if e["event"] == "tool_executed"]
    assert consumed["approval_id"] == key and consumed["decision_id"] == executed["decision_id"]
    assert executed["execution_id"] == result["execution_id"]
    assert "ORDER-1024" not in str(events) and "shipped" not in str(events)


@pytest.mark.parametrize("change", ["reject", "expire", "pause", "metadata", "policy"])
def test_order_status_invalidated_approval_cannot_lookup(reviewed_order, monkeypatch, change):
    from app.models import ApprovalRequest, utcnow

    api, adapter, action = reviewed_order
    monkeypatch.setattr(adapter, "lookup", lambda *_: pytest.fail("Unauthorized lookup"))
    key = api.post("/api/v1/execute", json={**action, "request_read_approval": True}).json()["approval_id"]
    choice = "reject" if change == "reject" else "approve"
    assert api.post(f"/api/v1/approvals/{key}/{choice}?organization_id=demo-org", headers=REVIEWER).status_code == 200
    if change == "pause":
        change_pause(api, "pause")
        change_pause(api, "resume")
    elif change == "policy":
        rules = {"allow_tools": ["get_order_status"], "deny_tools": [], "daily_limit": "100",
                 "approval_threshold": "0", "tool_order_scopes": {"get_order_status": {"allow_orders": []}}}
        path = "/api/v1/agents/agent-permitted/policies?organization_id=demo-org"
        assert api.post(path, headers=ADMIN, json={"version": "revoked", "rules": rules}).status_code == 201
    elif change in ("expire", "metadata"):
        with db.SessionLocal.begin() as session:
            approval = session.get(ApprovalRequest, key)
            if change == "expire":
                approval.expires_at = utcnow()
            else:
                approval.tool_version = approval.side_effect = approval.approval_reason = None
    result = api.post("/api/v1/execute", json={**action, "approval_id": key}).json()
    assert result["reason_codes"] == ["UNAUTHORIZED_RESOURCE" if change == "policy" else "INVALID_APPROVAL"]


@pytest.mark.parametrize("review", [False, True])
def test_order_status_rollback_and_concurrent_retry(order_reader, monkeypatch, review):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app import gateway
    from app.models import ExecutionIntent, ExecutionRecord

    api, _, action = order_reader
    if review:
        require_read_review(api)
        key = api.post("/api/v1/execute", json={**action, "request_read_approval": True}).json()["approval_id"]
        assert api.post(f"/api/v1/approvals/{key}/approve?organization_id=demo-org", headers=REVIEWER).status_code == 200
        action = {**action, "approval_id": key}
    append = gateway.append_audit

    def fail_execution_audit(session, org, payload):
        if payload["event"] == "tool_executed":
            raise RuntimeError("audit unavailable")
        return append(session, org, payload)

    with monkeypatch.context() as patch:
        patch.setattr(gateway, "append_audit", fail_execution_audit)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            api.post("/api/v1/execute", json=action)
    with db.SessionLocal() as session:
        assert session.query(ExecutionIntent).count() == session.query(ExecutionRecord).count() == 0

    start = Barrier(2, timeout=15)

    def submit():
        start.wait()
        return api.post("/api/v1/execute", json=action).json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(submit) for _ in range(2)]
        first, second = [request.result(timeout=30) for request in requests]
    if review:
        assert sorted([first["decision"], second["decision"]]) == ["ALLOW", "BLOCK"]
        first, blocked = (first, second) if first["decision"] == "ALLOW" else (second, first)
        assert blocked["reason_codes"] == ["INVALID_APPROVAL"]
    else:
        assert first == second
    assert first["execution_status"] == "SUCCEEDED"
    with db.SessionLocal() as session:
        assert session.query(ExecutionRecord).one().id == session.query(ExecutionIntent).one().execution_id


def test_order_status_rejects_unexpected_adapter_fields_and_stale_results(order_reader, monkeypatch):
    from app.environment import OrderStatus

    api, adapter, action = order_reader
    assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
    for value, reason in [
        (None, "ORDER_UNAVAILABLE"),
        ({"customer_id": "private", "status": "shipped"}, "ORDER_UNAVAILABLE"),
        (OrderStatus.PROCESSING, "IDEMPOTENCY_CONFLICT"),
    ]:
        monkeypatch.setattr(adapter, "lookup", lambda *_: value)
        response = api.post("/api/v1/execute", json=action).json()
        assert response["reason_codes"] == [reason] and "execution" not in response


def test_order_status_tenant_isolation_and_missing_order(order_reader):
    from app.models import Agent, Policy, RegisteredTool

    api, _, action = order_reader
    with db.SessionLocal.begin() as session:
        main_module.create_organization(session, "other", "Other tenant")
        original = session.get(Agent, action["agent_id"])
        session.add(Agent(id="other-reader", name="Reader", organization_id="other",
                          credential_hash=original.credential_hash))
        session.add(RegisteredTool(organization_id="other", name="get_order_status"))
        session.add(Policy(organization_id="other", agent_id="other-reader", version="reader",
                           rules=session.query(Policy).filter_by(version="reader").one().rules))
    assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
    foreign = {**action, "organization_id": "other", "agent_id": "other-reader"}
    missing = {**action, "parameters": {"order_id": "ORDER-999"}, "idempotency_key": "missing"}
    for payload in (foreign, missing):
        assert api.post("/api/v1/execute", json=payload).json() == {
            "decision": "BLOCK", "execution_status": "BLOCKED", "reason_codes": ["ORDER_UNAVAILABLE"],
        }


def test_changed_contract_version_cannot_consume_existing_approval(monkeypatch):
    from app.models import ApprovalRequest, DownstreamRefund, ExecutionRecord, RegisteredTool

    monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Unexpected dispatch"))
    with client() as api:
        payload = refund_payload(agent="approval", amount="150.00")
        approval = api.post("/api/v1/execute", json=payload).json()["approval_id"]
        assert api.post(f"/api/v1/approvals/{approval}/approve?organization_id=demo-org",
                        headers=REVIEWER).status_code == 200
        with db.SessionLocal.begin() as session:
            session.query(RegisteredTool).filter_by(organization_id="demo-org", name="issue_refund").one().version = "2"
        retry = api.post("/api/v1/execute", json={**payload, "approval_id": approval})
        assert retry.json()["reason_codes"] == ["UNREGISTERED_TOOL"]
        with db.SessionLocal() as session:
            assert session.get(ApprovalRequest, approval).consumed_at is None
            assert session.query(DownstreamRefund).count() == session.query(ExecutionRecord).count() == 0


def test_metrics_aggregate_only_authorized_tenant_decisions():
    from sqlalchemy import event
    from app.models import VerificationDecision

    path = "/api/v1/metrics?organization_id=demo-org"
    with client() as api:
        assert api.get(path, headers=REVIEWER).status_code == 401
        assert api.get(path.replace("demo-org", "other"), headers=ADMIN).status_code == 401
        empty = api.get(path, headers=ADMIN).json()
        assert empty["total_verification_requests"] == empty["average_verification_latency_ms"] == 0
        assert empty["policy_compliance"] == 100
        with db.SessionLocal.begin() as session:
            for org, decision, latency in [
                ("demo-org", "ALLOW", 1), ("demo-org", "BLOCK", 2),
                ("demo-org", "REQUIRE_APPROVAL", 4), ("other", "ALLOW", 10000),
            ]:
                session.add(VerificationDecision(
                    organization_id=org, agent_id="fixture", session_id="fixture", tool_name="issue_refund",
                    action_parameters={}, decision=decision, reason_codes=[], explanation="fixture",
                    policy_version="v1", latency_ms=latency,
                ))

        def unexpected_load(*args):
            pytest.fail("Metrics should not materialize decision records")

        event.listen(VerificationDecision, "load", unexpected_load)
        try:
            response = api.get(path, headers=ADMIN)
        finally:
            event.remove(VerificationDecision, "load", unexpected_load)
        assert response.status_code == 200
        assert response.json() == {
            "total_verification_requests": 3, "allowed_actions": 1, "blocked_actions": 1,
            "pending_approvals": 0, "active_agents": 3, "security_incidents": 1,
            "policy_compliance": 33.33, "average_verification_latency_ms": 2.33,
            "human_review_requests": 1, "synthetic_demo": True,
        }


def test_permitted_refund_executes_successfully():
    with client() as test_client:
        response = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-permitted",
            "session_id": "session-1",
            "credential": "demo-permitted-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "50.00"},
            "idempotency_key": "refund-permitted-1",
        })
        assert response.status_code == 200
        body = response.json()
        assert body["decision"] == "ALLOW"
        assert body["execution_status"] == "SUCCEEDED"
        assert body["execution"]["amount"] == "50.00"


def test_unauthorized_refund_is_blocked_and_never_executes(monkeypatch):
    def unexpected_dispatch(*args):
        pytest.fail("A blocked request invoked the refund tool")

    monkeypatch.setattr(main_module._environment, "execute_refund", unexpected_dispatch)
    with client() as test_client:
        response = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-unauthorized",
            "session_id": "session-2",
            "credential": "demo-unauthorized-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "50.00"},
            "idempotency_key": "refund-unauthorized-1",
        })
        assert response.status_code == 200
        body = response.json()
        assert body["decision"] == "BLOCK"
        assert body["execution_status"] == "BLOCKED"


def test_refund_requires_approval_before_execution(monkeypatch):
    from unittest.mock import Mock

    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    with client() as test_client:
        initial = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-approval",
            "session_id": "session-3",
            "credential": "demo-approval-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
            "idempotency_key": "refund-approval-1",
        })
        assert initial.json()["decision"] == "REQUIRE_APPROVAL"
        approval_id = initial.json()["approval_id"]
        dispatch.assert_not_called()
        denied = test_client.post(
            f"/api/v1/approvals/{approval_id}/approve",
            params={"organization_id": "demo-org"},
            headers={"Authorization": "Bearer demo-approval-key-123456"},
        )
        assert denied.status_code == 401

        approved = test_client.post(
            f"/api/v1/approvals/{approval_id}/approve",
            params={"organization_id": "demo-org"},
            headers=REVIEWER,
        )
        assert approved.status_code == 200

        executed = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-approval",
            "session_id": "session-3",
            "credential": "demo-approval-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
            "idempotency_key": "refund-approval-1",
            "approval_id": approval_id,
        })
        assert executed.json()["execution_status"] == "SUCCEEDED"
        replay = test_client.post("/api/v1/execute", json={
            "organization_id": "demo-org",
            "agent_id": "agent-approval",
            "session_id": "session-3",
            "credential": "demo-approval-key-123456",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
            "idempotency_key": "refund-approval-1",
            "approval_id": approval_id,
        })
        assert replay.json()["execution_status"] == "SUCCEEDED"
        dispatch.assert_called_once()
        reused = test_client.post("/api/v1/execute", json=refund_payload(
            agent="approval", amount="150.00", session_id="session-3",
            idempotency_key="another-key", approval_id=approval_id,
        ))
        assert reused.json()["reason_codes"] == ["INVALID_APPROVAL"]
        dispatch.assert_called_once()


def test_audit_summary_requires_tenant_admin_and_distinguishes_empty_history(monkeypatch):
    with client() as api:
        path = "/api/v1/audit/verify?organization_id="
        for headers in ({}, REVIEWER):
            assert api.get(path + "demo-org", headers=headers).status_code == 401
        assert api.get(path + "another-org", headers=ADMIN).status_code == 401
        response = api.get(path + "demo-org", headers=ADMIN)
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"organization_id": "demo-org", "valid": True, "verified_records": 0}
        monkeypatch.setattr(main_module, "verified_audit_head", lambda *_: None)
        assert api.get(path + "demo-org", headers=ADMIN).json() == {
            "organization_id": "demo-org", "valid": False, "verified_records": None,
        }


def test_checkpoint_is_opt_in_and_admin_only(monkeypatch):
    calls = []

    def check(db, organization_id):
        calls.append(organization_id)
        return {"status": "not_configured"}

    monkeypatch.setattr(main_module, "checkpoint_summary", check)
    with client() as api:
        path = "/api/v1/audit/verify?organization_id=demo-org"
        assert "checkpoint" not in api.get(path, headers=ADMIN).json()
        path += "&include_checkpoint=true"
        assert api.get(path, headers=REVIEWER).status_code == 401
        assert api.get(path.replace("demo-org", "another-org"), headers=ADMIN).status_code == 401
        assert not calls
        assert api.get(path, headers=ADMIN).json()["checkpoint"] == {"status": "not_configured"}
        assert calls == ["demo-org"]


def test_admin_compares_signed_prefix_separately_from_current_chain(tmp_path, monkeypatch):
    import json
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from app.audit import append_audit
    from app.audit_checkpoints import create_checkpoint

    key = Ed25519PrivateKey.generate()
    public = tmp_path / "public.pem"
    public.write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    path = tmp_path / "signed.json"
    monkeypatch.setenv("VERITYGRID_AUDIT_CHECKPOINTS", json.dumps({
        "demo-org": {"public_key": str(public), "checkpoint": str(path), "minimum_sequence": 1},
    }))
    with client() as api:
        with main_module.SessionLocal.begin() as session:
            append_audit(session, "demo-org", {"event": "first"})
            checkpoint = create_checkpoint(session, "demo-org", key)
            path.write_text(checkpoint.model_dump_json())
            append_audit(session, "demo-org", {"event": "later"})
        url = "/api/v1/audit/verify?organization_id=demo-org&include_checkpoint=true"
        response = api.get(url, headers=ADMIN)
        assert response.json() == {
            "organization_id": "demo-org", "valid": True, "verified_records": 2,
            "checkpoint": {"status": "verified", "sequence": 1, "signed_at": checkpoint.body.created_at.isoformat()},
        }
        other = Ed25519PrivateKey.generate().public_key()
        public.write_bytes(other.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
        result = api.get(url, headers=ADMIN).json()
        assert result["valid"] is True
        assert result["checkpoint"] == {"status": "failed"}


def test_audit_chain_is_valid():
    with client() as test_client:
        test_client.post("/api/v1/verify", headers={"Authorization": "Bearer demo-permitted-key-123456"}, json={
            "organization_id": "demo-org",
            "agent_id": "agent-permitted",
            "session_id": "session-audit",
            "tool_name": "issue_refund",
            "parameters": {"order_id": "ORDER-1024", "amount": "25.00"},
        })
        response = test_client.get("/api/v1/audit/verify", params={"organization_id": "demo-org"}, headers=ADMIN)
        assert response.json()["valid"] is True
        assert response.json()["verified_records"] == 1

def refund_payload(agent="permitted", amount="50.00", **overrides):
    return {
        "organization_id": "demo-org",
        "agent_id": f"agent-{agent}",
        "session_id": "session-1",
        "credential": f"demo-{agent}-key-123456",
        "tool_name": "issue_refund",
        "parameters": {"order_id": "ORDER-1024", "amount": amount},
        "idempotency_key": "refund-key",
        **overrides,
    }


@pytest.mark.parametrize(("limit", "reason"), [
    ("daily_limit", "DAILY_LIMIT_EXCEEDED"),
    ("monthly_limit", "MONTHLY_LIMIT_EXCEEDED"),
])
def test_concurrent_refunds_cannot_exceed_spending_limit(limit, reason):
    from concurrent.futures import ThreadPoolExecutor
    from app.models import Policy

    with client() as test_client:
        with db.SessionLocal.begin() as session:
            policy = session.query(Policy).filter_by(agent_id="agent-permitted").one()
            policy.rules = {**policy.rules, limit: "75.00"}

        def request(key):
            return test_client.post("/api/v1/execute", json=refund_payload(idempotency_key=key)).json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(request, ("first", "second")))
        assert sorted(result["execution_status"] for result in results) == ["BLOCKED", "SUCCEEDED"]
        assert any(result.get("reason_codes") == [reason] for result in results)


def test_monthly_spending_spans_utc_days_and_resets_at_month_boundary(monkeypatch):
    from datetime import datetime, timezone
    from decimal import Decimal
    from unittest.mock import Mock

    from app.models import ExecutionRecord, Policy

    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    current = datetime(2030, 12, 30, 23, 59, tzinfo=timezone.utc)
    monkeypatch.setattr("app.gateway.utcnow", lambda: current)
    monkeypatch.setattr("app.management.utcnow", lambda: current)
    budget_url = "/api/v1/agents/agent-permitted/budget?organization_id=demo-org"

    def refund(api, key, amount, agent="permitted"):
        payload = refund_payload(agent=agent, amount=amount, idempotency_key=key)
        return api.post("/api/v1/execute", json=payload).json()

    with client() as api:
        for agent in ("agent-permitted", "agent-approval"):
            with db.SessionLocal.begin() as session:
                policy = session.query(Policy).filter_by(agent_id=agent).one()
                policy.rules = {**policy.rules, "monthly_limit": "75.00"}
        first = refund(api, "first", "40.00")
        assert first["execution_status"] == "SUCCEEDED"
        current = datetime(2030, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
        assert refund(api, "second", "35.00")["execution_status"] == "SUCCEEDED"
        assert refund(api, "third", "10.00")["reason_codes"] == ["MONTHLY_LIMIT_EXCEEDED"]
        assert refund(api, "first", "40.00") == first
        assert dispatch.call_count == 2
        assert refund(api, "another-agent", "15.00", agent="approval")["execution_status"] == "SUCCEEDED"
        with db.SessionLocal.begin() as session:
            record = session.get(ExecutionRecord, first["execution_id"])
            record.result = record.result["tool_result"]

        assert api.get(budget_url, headers=REVIEWER).status_code == 401
        budget = api.get(budget_url, headers=ADMIN).json()
        assert budget["policy_status"] == "ACTIVE"
        assert Decimal(budget["daily"]["spent"]) == Decimal("35.00")
        assert Decimal(budget["monthly"]["spent"]) == Decimal("75.00")
        assert Decimal(budget["monthly"]["remaining"]) == 0
        assert datetime.fromisoformat(budget["monthly"]["resets_at"]) == datetime(2031, 1, 1, tzinfo=timezone.utc)

        current = datetime(2031, 1, 1, tzinfo=timezone.utc)
        budget = api.get(budget_url, headers=ADMIN).json()
        assert Decimal(budget["daily"]["spent"]) == Decimal(budget["monthly"]["spent"]) == 0
        assert Decimal(budget["monthly"]["remaining"]) == Decimal("75.00")
        assert refund(api, "third", "10.00")["execution_status"] == "SUCCEEDED"
        assert dispatch.call_count == 4
        records = api.get("/api/v1/audit/records?organization_id=demo-org", headers=ADMIN).json()
        assert any(row["payload"].get("reason") == "MONTHLY_LIMIT_EXCEEDED" for row in records)


@pytest.mark.skipif(not getenv("VERITYGRID_TEST_REDIS_URL"), reason="Requires Redis")
def test_rate_limit_applies_after_authentication_and_before_gateway_writes(monkeypatch):
    from unittest.mock import Mock

    from app import rate_limit
    from app.models import ExecutionRecord, VerificationDecision

    monkeypatch.setattr(rate_limit, "_KEY_PREFIX", f"veritygrid:test:{uuid4().hex}")
    monkeypatch.setattr(main_module.settings, "redis_url", getenv("VERITYGRID_TEST_REDIS_URL"))
    monkeypatch.setattr(main_module.settings, "rate_limit_requests", 1)
    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    payload = refund_payload()
    verify_payload = {key: value for key, value in payload.items() if key not in {"credential", "idempotency_key"}}
    auth = {"Authorization": f"Bearer {payload['credential']}"}

    with client() as test_client:
        invalid = test_client.post("/api/v1/execute", json={**payload, "credential": "invalid-credential"})
        assert invalid.json()["reason_codes"] == ["INVALID_CREDENTIAL"]
        assert test_client.post("/api/v1/verify", json=verify_payload).status_code == 401
        assert test_client.post("/api/v1/verify", headers=auth, json=verify_payload).json()["decision"] == "ALLOW"
        limited_verify = test_client.post("/api/v1/verify", headers=auth, json=verify_payload)
        assert limited_verify.status_code == 429
        assert test_client.post("/api/v1/simulate", headers=auth, json=verify_payload).status_code == 429
        assert 1 <= int(limited_verify.headers["Retry-After"]) <= main_module.settings.rate_limit_window_seconds

        assert test_client.post("/api/v1/execute", json=payload).json()["execution_status"] == "SUCCEEDED"
        assert test_client.post("/api/v1/execute", json=payload).status_code == 429
        limited_execute = test_client.post("/api/v1/execute", json={**payload, "idempotency_key": "second-refund"})
        assert limited_execute.status_code == 429
        assert 1 <= int(limited_execute.headers["Retry-After"]) <= main_module.settings.rate_limit_window_seconds

    dispatch.assert_called_once()
    with db.SessionLocal() as session:
        assert session.query(ExecutionRecord).count() == 1
        assert session.query(VerificationDecision).count() == 2


def test_failed_audit_write_rolls_back_refund(monkeypatch):
    import app.gateway as gateway_module
    from app.models import ExecutionIntent, ExecutionRecord, VerificationDecision

    append = gateway_module.append_audit

    def failing_append(session, organization, payload):
        if payload["event"] == "tool_executed":
            with db.SessionLocal() as observer:
                intent = observer.get(ExecutionIntent, ("demo-org", "refund-key"))
                assert intent is not None and intent.execution_id is None
            raise RuntimeError("audit unavailable")
        return append(session, organization, payload)

    with client() as test_client:
        monkeypatch.setattr(gateway_module, "append_audit", failing_append)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            test_client.post("/api/v1/execute", json=refund_payload())
        with db.SessionLocal() as session:
            assert session.query(ExecutionRecord).count() == 0
            assert session.query(VerificationDecision).count() == 0
            assert session.get(ExecutionIntent, ("demo-org", "refund-key")).execution_id is None

    monkeypatch.setattr(gateway_module, "append_audit", append)
    with client() as restarted:
        different = restarted.post("/api/v1/execute", json=refund_payload(amount="25.00")).json()
        assert different["reason_codes"] == ["IDEMPOTENCY_CONFLICT"]
        original = restarted.post("/api/v1/execute", json=refund_payload()).json()
        assert original["execution_status"] == "SUCCEEDED"
        assert restarted.post("/api/v1/execute", json=refund_payload()).json() == original
        with db.SessionLocal() as session:
            assert session.get(ExecutionIntent, ("demo-org", "refund-key")).execution_id == original["execution_id"]


def test_execution_intent_rechecks_credentials_after_reservation(monkeypatch):
    import app.gateway as gateway_module
    from app.models import Agent, ExecutionIntent

    transaction = db.write_transaction
    transactions = 0

    @contextmanager
    def disable_between_transactions(session):
        nonlocal transactions
        with transaction(session):
            yield
        transactions += 1
        if transactions == 1:
            with db.SessionLocal() as operator, transaction(operator):
                agent = operator.get(Agent, "agent-permitted")
                agent.active = False
                agent.disabled_at = main_module.utcnow()

    monkeypatch.setattr(gateway_module, "write_transaction", disable_between_transactions)
    monkeypatch.setattr(main_module._environment, "execute_refund",
                        lambda *_: pytest.fail("Disabled agent dispatched"))
    with client() as api:
        result = api.post("/api/v1/execute", json=refund_payload()).json()
        assert result["reason_codes"] == ["INVALID_CREDENTIAL"]
        with db.SessionLocal() as observer:
            assert observer.get(ExecutionIntent, ("demo-org", "refund-key")).execution_id is None


def test_nonexecuted_action_releases_intent_for_normal_retry():
    from app.models import ExecutionIntent

    with client() as api:
        blocked = api.post("/api/v1/execute", json=refund_payload(amount="999.00")).json()
        assert blocked["reason_codes"] == ["DAILY_LIMIT_EXCEEDED"]
        with db.SessionLocal() as observer:
            assert observer.get(ExecutionIntent, ("demo-org", "refund-key")) is None
        assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "SUCCEEDED"


def test_concurrent_exact_retries_complete_one_intent(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from unittest.mock import Mock

    from app.models import ExecutionIntent, ExecutionRecord

    start = Barrier(2)
    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)

    with client() as api, ThreadPoolExecutor(max_workers=2) as pool:
        def submit():
            start.wait(timeout=10)
            return api.post("/api/v1/execute", json=refund_payload()).json()

        first, second = [future.result(timeout=10) for future in (pool.submit(submit), pool.submit(submit))]
        assert first == second
        assert first["execution_status"] == "SUCCEEDED"
        dispatch.assert_called_once()
        with db.SessionLocal() as observer:
            assert observer.query(ExecutionRecord).count() == 1
            assert observer.query(ExecutionIntent).one().execution_id == first["execution_id"]


@pytest.mark.parametrize(("action", "expected"), [
    (refund_payload(), "ALLOW"),
    (refund_payload(agent="approval", amount="150.00"), "REQUIRE_APPROVAL"),
    (refund_payload(agent="unauthorized"), "BLOCK"),
    (refund_payload(amount="invalid"), "BLOCK"),
    (refund_payload(tool_name="unknown"), "BLOCK"),
])
def test_simulation_matches_verification_without_writes_or_dispatch(
    gateway_database, monkeypatch, tmp_path, action, expected,
):
    from sqlalchemy import event

    adapter = SimulatedDownstreamRefunds(tmp_path / "simulation.db")
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Unexpected dispatch"))
    payload = {k: v for k, v in action.items() if k not in {"credential", "idempotency_key"}}
    headers = {"Authorization": "Bearer " + action["credential"]}

    def forbid_writes(conn, cursor, statement, parameters, context, executemany):
        assert statement.split()[0].upper() in {"SELECT", "SAVEPOINT", "RELEASE"}

    with client() as api:
        event.listen(gateway_database, "before_cursor_execute", forbid_writes)
        try:
            simulated = api.post("/api/v1/simulate", json=payload, headers=headers).json()
            assert api.post("/api/v1/simulate", json=payload, headers=headers).json() == simulated
        finally:
            event.remove(gateway_database, "before_cursor_execute", forbid_writes)
        assert not adapter.submissions and not adapter.lookups
        verified = api.post("/api/v1/verify", json=payload, headers=headers).json()
        assert simulated["decision"] == expected
        assert simulated == {
            "mode": "SIMULATION",
            "tool_version": None if action["tool_name"] == "unknown" else "1",
            "side_effect": None if action["tool_name"] == "unknown" else "financial",
            **{k: verified[k] for k in ("decision", "reason_codes", "explanation", "policy_version")},
        }


def test_simulation_enforces_authentication_target_and_live_controls():
    payload = refund_payload()
    headers = {"Authorization": "Bearer " + payload.pop("credential")}
    payload.pop("idempotency_key")
    path = "/api/v1/simulate"
    with client() as api:
        assert api.post(path, json=payload).status_code == 401
        assert api.post(path, json=payload, headers=ADMIN).status_code == 401
        assert api.post(path, json={**payload, "organization_id": "other"}, headers=headers).status_code == 401
        assert api.post(path, json={**payload, "target_resource": "other"}, headers=headers).status_code == 422
        change_pause(api, "pause")
        assert api.post(path, json=payload, headers=headers).json()["reason_codes"] == ["ORGANIZATION_PAUSED"]
        change_pause(api, "resume")
        assert api.post(path, json=payload, headers=headers).json()["decision"] == "ALLOW"


class SimulatedDownstreamRefunds:
    contract = REFUND_V1
    idempotency = Idempotency.HOLD_LIFETIME
    adapter_id = "simulated-downstream"
    supports_recovery_replay = True

    def __init__(self, path, *, lose_response=False, defer=False):
        self.path = path
        self.lose_response = lose_response
        self.defer = defer
        self.submissions = []
        self.lookups = []
        with self.connection() as database:
            database.execute(
                "CREATE TABLE IF NOT EXISTS outcomes ("
                "operation_id TEXT PRIMARY KEY, organization_id TEXT, order_id TEXT, amount TEXT, status TEXT)"
            )

    @contextmanager
    def connection(self):
        database = connect(self.path)
        try:
            with database:
                yield database
        finally:
            database.close()

    def record(self, operation_id, organization_id, order_id, amount, status):
        with self.connection() as database:
            database.execute("INSERT OR IGNORE INTO outcomes VALUES (?, ?, ?, ?, ?)",
                             (operation_id, organization_id, order_id, str(amount), status))

    def lookup(self, operation_id, organization_id):
        from decimal import Decimal

        from app.downstream import DownstreamOutcome

        self.lookups.append(operation_id)
        with self.connection() as database:
            row = database.execute(
                "SELECT order_id, amount, status FROM outcomes WHERE operation_id = ? AND organization_id = ?",
                (operation_id, organization_id),
            ).fetchone()
        return DownstreamOutcome(row[2], row[0], Decimal(row[1])) if row else None

    def submit(self, operation_id, organization_id, order_id, amount):
        self.submissions.append(operation_id)
        if self.defer:
            return None
        self.record(operation_id, organization_id, order_id, amount, "SUCCEEDED")
        if self.lose_response:
            raise TimeoutError("Synthetic response lost after downstream commit")
        return self.lookup(operation_id, organization_id)


def test_invalid_adapter_binding_preserves_approval_until_corrected(monkeypatch, tmp_path):
    from app.models import ApprovalRequest, DownstreamRefund, ExecutionRecord

    adapter = SimulatedDownstreamRefunds(tmp_path / "downstream.db")
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    with client() as api:
        action = refund_payload(agent="approval", amount="120.00")
        key = api.post("/api/v1/execute", json=action).json()["approval_id"]
        assert api.post(f"/api/v1/approvals/{key}/approve?organization_id=demo-org", headers=REVIEWER).status_code == 200
        approved = {**action, "approval_id": key}
        with monkeypatch.context() as patch:
            patch.setattr(adapter, "contract", REFUND_V1.model_copy(update={"version": "2"}))
            result = api.post("/api/v1/execute", json=approved).json()
            assert result["reason_codes"] == ["INVALID_ADAPTER_BINDING"]
        assert not adapter.submissions and not adapter.lookups
        with db.SessionLocal() as session:
            assert session.get(ApprovalRequest, key).consumed_at is None
            assert session.query(DownstreamRefund).count() == session.query(ExecutionRecord).count() == 0
        assert api.post("/api/v1/execute", json=approved).json()["execution_status"] == "SUCCEEDED"
        assert len(adapter.submissions) == 1


def test_changed_adapter_reservation_cannot_settle_stale_result(monkeypatch, tmp_path):
    from app.models import DownstreamRefund, ExecutionRecord

    adapter = SimulatedDownstreamRefunds(tmp_path / "downstream.db")
    original = adapter.submit

    def change_binding(*args):
        outcome = original(*args)
        with db.SessionLocal.begin() as session:
            session.query(DownstreamRefund).one().adapter_id = "other-account"
        return outcome

    monkeypatch.setattr(adapter, "submit", change_binding)
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    with client() as api:
        for _ in range(2):
            assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "PENDING"
        assert len(adapter.submissions) == 1
        with db.SessionLocal() as session:
            assert session.query(DownstreamRefund).one().adapter_id == "other-account"
            assert session.query(ExecutionRecord).count() == 0


@pytest.mark.parametrize("field", ["decision_id", "reserved_at"])
def test_refund_settlement_preserves_approval_and_spending_period(monkeypatch, tmp_path, field):
    from datetime import timedelta
    from app.models import ApprovalRequest, AuditRecord, DownstreamRefund, ExecutionRecord

    adapter = SimulatedDownstreamRefunds(tmp_path / "downstream.db")
    submit = adapter.submit
    original = {}

    def change_reservation(*args):
        outcome = submit(*args)
        with db.SessionLocal.begin() as session:
            hold = session.query(DownstreamRefund).one()
            original.update(decision_id=hold.decision_id, reserved_at=hold.reserved_at)
            if field == "decision_id":
                hold.decision_id = str(uuid4())
            else:
                hold.reserved_at -= timedelta(days=1)
        return outcome

    monkeypatch.setattr(adapter, "submit", change_reservation)
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    with client() as api:
        action = refund_payload(agent="approval", amount="120.00")
        key = api.post("/api/v1/execute", json=action).json()["approval_id"]
        assert api.post(f"/api/v1/approvals/{key}/approve?organization_id=demo-org", headers=REVIEWER).is_success
        action["approval_id"] = key
        assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "PENDING"
        with db.SessionLocal.begin() as session:
            assert session.get(ApprovalRequest, key).consumed_at is not None
            assert session.query(ExecutionRecord).count() == 0
            assert not any(row.payload["event"] == "tool_executed" for row in session.query(AuditRecord))
            setattr(session.query(DownstreamRefund).one(), field, original[field])
        assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
        assert len(adapter.submissions) == 1
        with db.SessionLocal() as session:
            assert session.query(ExecutionRecord).one().created_at == original["reserved_at"]
            events = [row.payload for row in session.query(AuditRecord)]
            for event in ("approval_consumed", "downstream_refund_reserved", "tool_executed"):
                assert [e["decision_id"] for e in events if e["event"] == event] == [original["decision_id"]]


def test_refund_monitor_reconciles_holds_while_paused_without_replay(monkeypatch, tmp_path):
    from datetime import timedelta
    from decimal import Decimal

    from app import refund_monitor
    from app.models import DownstreamRefund, utcnow

    adapter = SimulatedDownstreamRefunds(tmp_path / "downstream.db", defer=True)
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    monkeypatch.setattr(refund_monitor, "SessionLocal", db.SessionLocal)
    action = refund_payload()
    with client() as api:
        assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "PENDING"
        operation, = adapter.submissions
        change_pause(api, "pause")
        now = utcnow()
        monkeypatch.setattr(refund_monitor, "utcnow", lambda: now)
        with db.SessionLocal.begin() as session:
            session.get(DownstreamRefund, operation).reserved_at = now - timedelta(hours=48)
        summary = refund_monitor.report(None, limit=10, review_hours=24)
        assert summary["status"] == "REVIEW" and summary["needs_review"] == 1
        assert summary["holds"] == summary["due"] == 1
        assert refund_monitor.run_pass(adapter, limit=5) == [
            {"kind": "hold", "id": operation, "outcome": "PENDING"},
        ]
        with db.SessionLocal() as session:
            assert session.get(DownstreamRefund, operation).monitor_attempts == 1
        adapter.record(operation, "demo-org", "ORDER-1024", Decimal("50.00"), "SUCCEEDED")
        assert refund_monitor.run_pass(adapter, limit=5) == []
        assert refund_monitor.report(None, limit=1, review_hours=24)["due"] == 0
        now += timedelta(minutes=5)
        assert refund_monitor.run_pass(adapter, limit=1)[0]["outcome"] == "SUCCEEDED"
        assert refund_monitor.report(None, limit=1, review_hours=24)["status"] == "CLEAR"
        assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
        assert adapter.submissions == [operation] and adapter.lookups == [operation, operation]
        records = api.get("/api/v1/audit/records?organization_id=demo-org", headers=ADMIN).json()
        checks = [r["payload"] for r in records if r["payload"]["event"] == "downstream_refund_recovery_requested"]
        assert len(checks) == 2
        assert all(row["operator_id"] == "refund-monitor" and row["action"] == "reconcile" for row in checks)
        assert api.get("/api/v1/audit/verify?organization_id=demo-org", headers=ADMIN).json()["valid"]


def test_signed_stripe_event_requires_fresh_receipt_and_survives_restart(monkeypatch):
    import hmac
    import json
    import time

    import httpx
    from app.models import StripeTestEvent
    from app.process_stripe_events import process_event
    from app.stripe_test_refunds import StripeTestRefundAdapter

    secret = "whsec_" + "ab" * 24
    path = "/api/v1/webhooks/stripe-test"
    requests = []
    receipt = {
        "id": "re_event", "object": "refund", "charge": "ch_event", "amount": 5000,
        "currency": "usd", "status": "succeeded",
    }

    def provider(method, url, *, headers, **kwargs):
        requests.append(method)
        if url.endswith("/charges/ch_event"):
            return httpx.Response(200, json={
                "object": "charge", "id": "ch_event", "currency": "usd", "livemode": False,
                "paid": True, "captured": True, "status": "succeeded", "amount_refunded": 0,
                "payment_method_details": {"type": "card", "card": {"brand": "visa", "last4": "4242"}},
            })
        if method == "POST":
            receipt["metadata"] = {"veritygrid_operation": headers["Idempotency-Key"]}
        else:
            assert url.endswith("/refunds/re_event")
        return httpx.Response(200, json=receipt)

    def deliver(event_id, **changes):
        body = json.dumps({
            "id": event_id, "object": "event", "type": "refund.failed", "livemode": False,
            "data": {"object": {**receipt, "status": "failed", **changes}},
        }).encode()
        timestamp = str(int(time.time()))
        signature = hmac.digest(secret.encode(), timestamp.encode() + b"." + body, "sha256").hex()
        response = api.post(path, content=body, headers={"Stripe-Signature": f"t={timestamp},v1={signature}"})
        assert response.status_code == 204

    def process(event_id):
        with db.SessionLocal() as session:
            return process_event(session, event_id, adapter)

    adapter = StripeTestRefundAdapter("sk_test_fixture", "ch_event")
    monkeypatch.setattr(httpx, "request", provider)
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    with client() as api:
        assert api.post(path).status_code == 404
        posted = api.post("/api/v1/execute", json=refund_payload()).json()
        assert posted["execution_status"] == "SUCCEEDED"

    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_CHARGE", "ch_event")
    with client() as api:
        deliver("evt_failure")
        deliver("evt_mismatch", amount=4999)
        deliver("evt_unbound", id="re_unbound")
        assert process("evt_mismatch") == process("evt_unbound") == "PENDING"
        assert requests == ["GET", "POST"]
        assert process("evt_failure") == "PENDING"
        assert api.post("/api/v1/execute", json=refund_payload()).json() == posted

    with client() as api:
        receipt["status"] = "failed"
        assert process("evt_failure") == "FAILURE_RECORDED"
        count = len(requests)
        deliver("evt_failure")
        deliver("evt_redelivery")
        assert process("evt_failure") == process("evt_redelivery") == "FAILURE_RECORDED"
        assert len(requests) == count and requests.count("POST") == 1
        cached = api.post("/api/v1/execute", json=refund_payload()).json()
        assert cached["execution_id"] == posted["execution_id"] and cached["execution_status"] == "FAILED"
        with db.SessionLocal() as session:
            assert session.get(StripeTestEvent, "evt_failure").processed_at is not None
            assert session.get(StripeTestEvent, "evt_mismatch").processed_at is None
        audit = api.get("/api/v1/audit/records?organization_id=demo-org", headers=ADMIN).json()
        checks = [row["payload"] for row in audit if row["payload"]["event"] == "refund_receipt_checked"]
        assert [event["reconciliation_status"] for event in checks] == ["CONFIRMED", "CORRECTED"]
        assert checks[-1]["operator_id"] == "stripe-test-worker" and "evt_failure" in checks[-1]["reason"]
        assert api.get("/api/v1/audit/verify?organization_id=demo-org", headers=ADMIN).json()["valid"]


def test_stripe_test_refund_only_reconciles_by_lookup_after_timeout(monkeypatch):
    from datetime import timedelta

    import httpx
    from app.models import DownstreamRefund, utcnow
    from app.stripe_test_refunds import StripeTestRefundAdapter

    submissions = []
    receipts = []

    def stripe(method, url, *, headers, **options):
        if url.endswith("/charges/ch_fixture"):
            assert method == "GET"
            return httpx.Response(200, json={
                "id": "ch_fixture", "object": "charge", "currency": "usd", "livemode": False,
                "paid": True, "captured": True, "status": "succeeded", "amount_refunded": 0,
                "payment_method_details": {"type": "card", "card": {"brand": "visa", "last4": "4242"}},
            })
        assert url == "https://api.stripe.com/v1/refunds"
        if method == "POST":
            submissions.append(headers["Idempotency-Key"])
            raise httpx.ReadTimeout("Test refund response lost")
        assert method == "GET" and "Idempotency-Key" not in headers
        return httpx.Response(200, json={"object": "list", "has_more": False, "data": receipts})

    monkeypatch.setattr(httpx, "request", stripe)
    adapter = StripeTestRefundAdapter("sk_test_fixture", "ch_fixture")
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    holds = "/api/v1/refund-holds"
    org = "?organization_id=demo-org"
    with client() as api:
        def execute():
            return api.post("/api/v1/execute", json=refund_payload()).json()

        assert execute()["execution_status"] == "PENDING"
        # Simulate a hold older than Stripe's guaranteed key retention.
        with db.SessionLocal.begin() as session:
            session.query(DownstreamRefund).one().reserved_at = utcnow() - timedelta(hours=48)
        hold, = api.get(holds + org, headers=ADMIN).json()
        operation = hold["operation_id"]
        replay = api.post(f"{holds}/{operation}/replay{org}", headers=ADMIN, json={"reason": "Check replay"})
        assert replay.status_code == 409 and replay.json()["detail"] == "DOWNSTREAM_REPLAY_UNAVAILABLE"
        assert execute()["execution_status"] == "PENDING"
        receipt = {
            "id": "re_fixture", "object": "refund", "amount": 5000, "charge": "ch_fixture",
            "currency": "usd", "metadata": {"veritygrid_operation": operation}, "status": "succeeded",
        }
        for ambiguous in ([{**receipt, "status": "pending"}], [{**receipt, "amount": 4999}],
                          [receipt, {**receipt, "id": "re_duplicate"}]):
            receipts[:] = ambiguous
            assert execute()["execution_status"] == "PENDING"
            assert api.get(holds + org, headers=ADMIN).json() == [hold]
        receipts[:] = [receipt]
        posted = execute()
        assert posted["execution_status"] == "SUCCEEDED"
        assert execute() == posted
        assert submissions == [operation]
        assert api.get(holds + org, headers=ADMIN).json() == []
        assert api.get("/api/v1/audit/verify" + org, headers=ADMIN).json()["valid"]


def test_posted_stripe_refund_late_failure_is_atomic_and_never_replayed(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from decimal import Decimal
    from threading import Event

    import httpx
    import app.gateway as gateway_module
    from app.models import ExecutionRecord
    from app.stripe_test_refunds import StripeTestRefundAdapter

    requests = []
    receipt = {
        "id": "re_original", "object": "refund", "charge": "ch_fixture", "amount": 5000,
        "currency": "usd", "status": "succeeded",
    }

    def stripe(method, url, *, headers, **options):
        requests.append((method, url))
        if url.endswith("/charges/ch_fixture"):
            assert method == "GET"
            return httpx.Response(200, json={
                "id": "ch_fixture", "object": "charge", "currency": "usd", "livemode": False,
                "paid": True, "captured": True, "status": "succeeded", "amount_refunded": 0,
                "payment_method_details": {"type": "card", "card": {"brand": "visa", "last4": "4242"}},
            })
        if method == "POST":
            assert url.endswith("/refunds")
            receipt["metadata"] = {"veritygrid_operation": headers["Idempotency-Key"]}
        else:
            assert method == "GET" and url.endswith("/refunds/re_original")
            assert "Idempotency-Key" not in headers
        return httpx.Response(200, json=receipt)

    monkeypatch.setattr(httpx, "request", stripe)
    adapter = StripeTestRefundAdapter("sk_test_fixture", "ch_fixture")
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    tenant = "?organization_id=demo-org"
    with client() as api:
        action = refund_payload()
        posted = api.post("/api/v1/execute", json=action).json()
        assert posted["execution_status"] == "SUCCEEDED" and "re_original" not in str(posted)
        execution_id = posted["execution_id"]

    # Re-open the application to prove the binding survives a new session.
    with client() as api:
        path = f"/api/v1/refund-executions/{execution_id}/reconcile"
        reason = {"reason": "Check delayed refund failure"}

        def reconcile():
            response = api.post(path + tenant, headers=ADMIN, json=reason)
            assert response.status_code == 200
            return response.json()["reconciliation_status"]

        def spending():
            budget = api.get("/api/v1/agents/agent-permitted/budget" + tenant, headers=ADMIN).json()
            return [Decimal(budget[period]["spent"]) for period in ("daily", "monthly")]

        def verify():
            return api.post("/api/v1/task-contracts/synthetic-refund/versions/1/verify" + tenant, headers=ADMIN, json={
                "agent_id": action["agent_id"], "expected_outcome": action["parameters"],
                "evidence_reference": {"execution_id": execution_id},
            }).json()["reason_code"]

        assert api.post(path + tenant, headers=REVIEWER, json=reason).status_code == 401
        assert api.post(path + "?organization_id=other", headers=ADMIN, json=reason).status_code == 401
        assert api.post(path + tenant, headers=ADMIN, json={**reason, "receipt_id": "other"}).status_code == 422
        with monkeypatch.context() as patch:
            patch.setattr(adapter, "adapter_id", "different-account")
            assert api.post(path + tenant, headers=ADMIN, json=reason).status_code == 409
        assert len(requests) == 2
        assert reconcile() == "CONFIRMED"
        assert verify() == "EVIDENCE_MATCHED"
        change_pause(api, "pause")
        receipt.update(status="failed", amount=4999)
        assert reconcile() == "UNCONFIRMED"
        receipt.update(amount=5000)

        def fail_audit(*args, **kwargs):
            raise RuntimeError("audit unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(gateway_module, "append_audit", fail_audit)
            with pytest.raises(RuntimeError, match="audit unavailable"):
                reconcile()
        assert spending() == [50, 50]
        assert api.post("/api/v1/execute", json=action).json() == posted
        # Pause a successful lookup while a second operator posts the failure.
        ready, release = Event(), Event()
        lookup = adapter.lookup_receipt

        def delayed_lookup(*args):
            result = lookup(*args)
            if result.status == "SUCCEEDED":
                ready.set()
                assert release.wait(timeout=10)
            return result

        with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
            patch.setattr(adapter, "lookup_receipt", delayed_lookup)
            receipt.update(status="succeeded")
            stale = pool.submit(reconcile)
            try:
                assert ready.wait(timeout=10)
                receipt.update(status="failed")
                assert reconcile() == "CORRECTED"
            finally:
                release.set()
            assert stale.result(timeout=10) == "ALREADY_FAILED"
        assert spending() == [0, 0]
        assert verify() == "EXECUTION_NOT_SUCCESSFUL"
        count = len(requests)
        assert reconcile() == "ALREADY_FAILED"
        cached = api.post("/api/v1/execute", json=action).json()
        assert cached["execution_id"] == execution_id and cached["execution_status"] == "FAILED"
        assert cached["execution"]["reason"] == "STRIPE_FAILED"
        assert len(requests) == count and sum(method == "POST" for method, _ in requests) == 1
        with db.SessionLocal() as observer:
            record = observer.query(ExecutionRecord).one()
            assert record.result["original_tool_result"] == posted["execution"]
            assert record.result["receipt"]["receipt_id"] == "re_original"
        audit = api.get("/api/v1/audit/records" + tenant, headers=ADMIN).json()
        checks = [row["payload"] for row in audit if row["payload"]["event"] == "refund_receipt_checked"]
        assert [event["reconciliation_status"] for event in checks] == ["CONFIRMED", "UNCONFIRMED", "CORRECTED"]
        assert checks[-1]["operator_id"] == "demo-admin" and checks[-1]["reason"] == reason["reason"]
        assert api.get("/api/v1/audit/verify" + tenant, headers=ADMIN).json()["valid"]


def test_sandbox_lost_response_reconciles_after_restart(monkeypatch, tmp_path):
    import httpx
    from app.refund_sandbox import create_sandbox
    from app.models import DownstreamRefund, ExecutionRecord

    path = tmp_path / "sandbox.db"
    token = "ad" * 32
    sandbox = create_sandbox(path, token)
    monkeypatch.setenv("VERITYGRID_SANDBOX_TOKEN", token)
    monkeypatch.setenv("VERITYGRID_SANDBOX_LEDGER_ID", sandbox.state.ledger_id)
    calls = []

    def transport(method, url, *, headers, trust_env, follow_redirects, timeout, **options):
        assert not trust_env and not follow_redirects and timeout > 0
        assert url.startswith("http://127.0.0.1:8765/ledgers/")
        assert headers == {"Authorization": f"Bearer {token}"}
        if method == "PUT":
            assert set(options["json"]) == {"organization_id", "order_id", "amount"}
        calls.append((method, url))
        response = service.request(method, url, headers=headers, **options)
        assert response.status_code == 200
        if len(calls) == 1:
            raise httpx.ReadTimeout("Receipt lost after commit")
        return response

    monkeypatch.setattr(httpx, "request", transport)
    with TestClient(sandbox) as service, client() as api:
        assert api.post("/api/v1/execute", json=refund_payload("unauthorized")).json()["decision"] == "BLOCK"
        assert not calls
        assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "PENDING"
        with db.SessionLocal() as observer:
            hold = observer.query(DownstreamRefund).one()
            assert hold.adapter_id == f"local-sandbox:{sandbox.state.ledger_id}"
            assert calls[0][1].endswith(hold.id)
            assert observer.query(ExecutionRecord).count() == 0

    with TestClient(create_sandbox(path, token)) as service, client() as api:
        posted = api.post("/api/v1/execute", json=refund_payload()).json()
        assert posted["execution_status"] == "SUCCEEDED"
        assert api.post("/api/v1/execute", json=refund_payload()).json() == posted
        assert calls == [("PUT", calls[0][1]), ("GET", calls[0][1])]
        check = api.post(
            f"/api/v1/refund-executions/{posted['execution_id']}/reconcile?organization_id=demo-org",
            headers=ADMIN, json={"reason": "Confirm the original sandbox receipt"},
        )
        assert check.json()["reconciliation_status"] == "CONFIRMED"
        assert calls[2:] == [("GET", calls[0][1])]
        declined = refund_payload(idempotency_key="decline", parameters={"order_id": "ORDER-2000", "amount": "5.00"})
        failure = api.post("/api/v1/execute", json=declined).json()
        assert failure["execution_status"] == "FAILED"
        assert failure["execution"]["reason"] == "SANDBOX_DECLINED"
        with db.SessionLocal() as observer:
            assert observer.query(DownstreamRefund).count() == 0
            assert observer.query(ExecutionRecord).count() == 2
        assert api.get("/api/v1/audit/verify?organization_id=demo-org", headers=ADMIN).json()["valid"]


def approved_refund(api):
    action = refund_payload(agent="approval", amount="150.00")
    key = api.post("/api/v1/execute", json=action).json()["approval_id"]
    assert api.post(f"/api/v1/approvals/{key}/approve?organization_id=demo-org", headers=REVIEWER).status_code == 200
    return {**action, "approval_id": key}


def test_other_tenant_cannot_use_approval_or_read_cached_execution():
    from app.models import Agent, ApprovalRequest, Policy, RegisteredTool

    with client() as api:
        action = approved_refund(api)
        with db.SessionLocal.begin() as session:
            main_module.create_organization(session, "other", "Other tenant")
            # Deliberately share the credential, policy version, order, session and key.
            original = session.get(Agent, action["agent_id"])
            policy = session.query(Policy).filter_by(agent_id=original.id).one()
            session.add(Agent(id="other-agent", name="Other", organization_id="other",
                              credential_hash=original.credential_hash))
            session.flush()
            session.add(RegisteredTool(organization_id="other", name="issue_refund"))
            session.add(Policy(organization_id="other", agent_id="other-agent",
                               version=policy.version, rules=policy.rules, active=True))
        foreign = {**action, "organization_id": "other", "agent_id": "other-agent"}
        def assert_foreign_denied():
            denied = api.post("/api/v1/execute", json=foreign).json()
            assert denied["reason_codes"] == ["INVALID_APPROVAL"] and "execution_id" not in denied

        assert_foreign_denied()
        with db.SessionLocal() as session:
            assert session.get(ApprovalRequest, action["approval_id"]).consumed_at is None
        assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
        assert_foreign_denied()


def test_policy_change_after_simulation_blocks_execution(monkeypatch):
    monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Unexpected dispatch"))
    action = refund_payload()
    auth = {"Authorization": "Bearer " + action["credential"]}
    with client() as api:
        assert api.post("/api/v1/simulate", headers=auth, json=action).json()["decision"] == "ALLOW"
        response = api.post("/api/v1/agents/agent-permitted/policies?organization_id=demo-org", headers=ADMIN, json={
            "version": "stop-refunds", "rules": {
                "allow_tools": ["issue_refund"], "deny_tools": [], "daily_limit": "500",
                "approval_threshold": "100", "effect_rules": {"financial": "BLOCK"},
            },
        })
        assert response.status_code == 201
        denied = api.post("/api/v1/execute", json=action).json()
        assert denied["reason_codes"] == ["EXPLICIT_EFFECT_DENY"]
        current = api.post("/api/v1/simulate", headers=auth, json=action).json()
        assert current["policy_version"] == "stop-refunds" and current["reason_codes"] == denied["reason_codes"]


def test_concurrent_distinct_keys_cannot_spend_one_approval_twice(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from unittest.mock import Mock

    from app.models import ExecutionIntent, ExecutionRecord

    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    start = Barrier(2, timeout=15)
    with client() as api, ThreadPoolExecutor(max_workers=2) as pool:
        action = approved_refund(api)

        def submit(key):
            start.wait()
            return api.post("/api/v1/execute", json={**action, "idempotency_key": key}).json()

        results = list(pool.map(submit, ["first", "second"]))
        winner, = [result for result in results if result["execution_status"] == "SUCCEEDED"]
        loser, = [result for result in results if result["execution_status"] == "BLOCKED"]
        assert loser["reason_codes"] == ["INVALID_APPROVAL"]
        dispatch.assert_called_once()
        with db.SessionLocal() as session:
            assert session.query(ExecutionIntent).one().execution_id == winner["execution_id"]
            assert session.query(ExecutionRecord).one().id == winner["execution_id"]


def test_concurrent_approved_retries_recover_after_downstream_commit(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.models import ApprovalRequest, DownstreamRefund, ExecutionRecord

    ledger = tmp_path / "downstream.db"
    adapter = SimulatedDownstreamRefunds(ledger)
    submit = adapter.submit

    def interrupt_after_commit(*args):
        submit(*args)
        raise RuntimeError("Interrupted after provider commit")

    monkeypatch.setattr(adapter, "submit", interrupt_after_commit)
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    with client() as api:
        action = approved_refund(api)
        with pytest.raises(RuntimeError, match="Interrupted after provider commit"):
            api.post("/api/v1/execute", json=action)
        with db.SessionLocal() as session:
            operation = session.query(DownstreamRefund).one().id
            assert adapter.submissions == [operation]
            assert session.query(ExecutionRecord).count() == 0
            assert session.get(ApprovalRequest, action["approval_id"]).consumed_at is not None
        tool, = api.get(TOOLS, headers=ADMIN).json()["tools"]
        assert api.put(TOOLS, headers=ADMIN, json={
            "registration_id": tool["id"], "tool_version": "1", "expected_version": 1,
            "active": False, "reason": "Investigating interrupted request",
        }).status_code == 200

    recovered = SimulatedDownstreamRefunds(ledger)
    lookup = recovered.lookup
    both_read = Barrier(2, timeout=15)

    def simultaneous_lookup(*args):
        outcome = lookup(*args)
        both_read.wait()
        return outcome

    monkeypatch.setattr(recovered, "lookup", simultaneous_lookup)
    main_module.app.state.downstream_refunds = recovered
    with client() as api, ThreadPoolExecutor(max_workers=2) as pool:
        def retry():
            return api.post("/api/v1/execute", json=action).json()

        requests = [pool.submit(retry) for _ in range(2)]
        first, second = [request.result(timeout=30) for request in requests]
        assert first == second == retry()
        assert first["execution_status"] == "SUCCEEDED"
        assert recovered.lookups == [operation, operation] and not recovered.submissions
        fresh = api.post("/api/v1/execute", json={**action, "idempotency_key": "new"}).json()
        assert fresh["reason_codes"] == ["UNREGISTERED_TOOL"]
        with db.SessionLocal() as session:
            assert session.query(DownstreamRefund).count() == 0
            assert session.query(ExecutionRecord).one().id == first["execution_id"]
        tenant = {"organization_id": "demo-org"}
        events = [row["payload"] for row in api.get("/api/v1/audit/records", params=tenant, headers=ADMIN).json()]
        consumed, = [e for e in events if e["event"] == "approval_consumed"]
        posted, = [e for e in events if e["event"] == "tool_executed"]
        assert posted["operation_id"] == operation and posted["decision_id"] == consumed["decision_id"]
        assert api.get("/api/v1/audit/verify", params=tenant, headers=ADMIN).json()["valid"]


def test_downstream_timeout_reconciles_on_exact_retry_after_restart(monkeypatch, tmp_path):
    from decimal import Decimal

    from app.models import DownstreamRefund, ExecutionRecord

    path = tmp_path / "downstream.db"
    adapter = SimulatedDownstreamRefunds(path, lose_response=True)
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    budget_url = "/api/v1/agents/agent-permitted/budget?organization_id=demo-org"
    with client() as api:
        result = api.post("/api/v1/execute", json=refund_payload()).json()
        assert result["execution_status"] == "PENDING"
        assert result["reason_codes"] == ["DOWNSTREAM_OUTCOME_UNKNOWN"]
        assert len(adapter.submissions) == 1
        with db.SessionLocal() as observer:
            assert observer.query(DownstreamRefund).one().id == adapter.submissions[0]
            assert observer.query(ExecutionRecord).count() == 0
        budget = api.get(budget_url, headers=ADMIN).json()["daily"]
        assert Decimal(budget["spent"]) == 0
        assert Decimal(budget["reserved"]) == Decimal("50.00")
        assert Decimal(budget["remaining"]) == Decimal("450.00")
        change_pause(api, "pause")

    recovered = SimulatedDownstreamRefunds(path)
    main_module.app.state.downstream_refunds = recovered
    with client() as api:
        changed = api.post("/api/v1/execute", json=refund_payload(amount="25.00")).json()
        assert changed["reason_codes"] == ["IDEMPOTENCY_CONFLICT"]
        posted = api.post("/api/v1/execute", json=refund_payload()).json()
        assert posted["execution_status"] == "SUCCEEDED"
        assert recovered.lookups == adapter.submissions
        assert recovered.submissions == []
        assert api.post("/api/v1/execute", json=refund_payload()).json() == posted
        budget = api.get(budget_url, headers=ADMIN).json()["daily"]
        assert Decimal(budget["spent"]) == Decimal("50.00")
        assert Decimal(budget["reserved"]) == 0
        assert Decimal(budget["remaining"]) == Decimal("450.00")
        with db.SessionLocal() as observer:
            assert observer.query(DownstreamRefund).count() == 0
            assert observer.query(ExecutionRecord).count() == 1
        audit = api.get("/api/v1/audit/records?organization_id=demo-org", headers=ADMIN).json()
        events = [record["payload"]["event"] for record in audit
                  if record["payload"].get("operation_id") == adapter.submissions[0]]
        assert events == ["downstream_refund_reserved", "tool_executed"]


def test_unresolved_downstream_reserves_budget_until_confirmed_failure(monkeypatch, tmp_path):
    from decimal import Decimal

    from app.downstream import DownstreamOutcome
    from app.models import Policy

    adapter = SimulatedDownstreamRefunds(tmp_path / "downstream.db", defer=True)
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    with client() as api:
        with db.SessionLocal.begin() as session:
            policy = session.query(Policy).filter_by(agent_id="agent-permitted").one()
            policy.rules = {**policy.rules, "daily_limit": "75.00"}

        assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "PENDING"
        alternate = refund_payload(amount="30.00", idempotency_key="another-refund")
        assert api.post("/api/v1/execute", json=alternate).json()["reason_codes"] == ["DAILY_LIMIT_EXCEEDED"]
        assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "PENDING"
        assert len(adapter.submissions) == 1
        with monkeypatch.context() as patch:
            patch.setattr(adapter, "lookup", lambda *_: DownstreamOutcome("SUCCEEDED", "ORDER-2000", Decimal("50.00")))
            assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "PENDING"
        adapter.record(adapter.submissions[0], "demo-org", "ORDER-1024", "50.00", "FAILED")
        assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "FAILED"
        adapter.defer = False
        assert api.post("/api/v1/execute", json=alternate).json()["execution_status"] == "SUCCEEDED"
        assert len(adapter.submissions) == 2


def test_downstream_reconciliation_survives_local_audit_rollback(monkeypatch, tmp_path):
    import app.gateway as gateway_module
    from app.models import DownstreamRefund, ExecutionRecord

    adapter = SimulatedDownstreamRefunds(tmp_path / "downstream.db")
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    append = gateway_module.append_audit

    def fail_ledger_audit(session, organization, payload):
        if payload["event"] == "tool_executed":
            raise RuntimeError("audit unavailable")
        return append(session, organization, payload)

    with client() as api:
        with monkeypatch.context() as patch:
            patch.setattr(gateway_module, "append_audit", fail_ledger_audit)
            with pytest.raises(RuntimeError, match="audit unavailable"):
                api.post("/api/v1/execute", json=refund_payload())
        with db.SessionLocal() as observer:
            assert observer.query(DownstreamRefund).count() == 1
            assert observer.query(ExecutionRecord).count() == 0
        assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "SUCCEEDED"
        assert len(adapter.submissions) == 1


def test_operator_recovers_downstream_crash_before_submission(monkeypatch, tmp_path):
    from app.gateway import Gateway
    from app.models import DownstreamRefund

    adapter = SimulatedDownstreamRefunds(tmp_path / "downstream.db")
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)

    def interrupt_before_submission(*_):
        raise RuntimeError("Simulated process interruption")

    with client() as api:
        with monkeypatch.context() as patch:
            patch.setattr(Gateway, "_resolve_downstream", interrupt_before_submission)
            with pytest.raises(RuntimeError, match="Simulated process interruption"):
                api.post("/api/v1/execute", json=refund_payload())
        with db.SessionLocal() as observer:
            operation_id = observer.query(DownstreamRefund).one().id
        assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "PENDING"
        assert adapter.lookups == [operation_id]
        assert adapter.submissions == []

        holds = "/api/v1/refund-holds"
        org_query = "?organization_id=demo-org"
        action_url = f"{holds}/{operation_id}"
        reason = {"reason": "Recover interrupted dispatch"}
        assert api.get(holds + org_query, headers=REVIEWER).status_code == 401
        assert api.post(f"{action_url}/replay{org_query}", headers=REVIEWER, json=reason).status_code == 401
        assert api.post(f"{action_url}/replay?organization_id=other-org", headers=ADMIN, json=reason).status_code == 401
        assert api.get(holds + org_query, headers=ADMIN).json()[0]["operation_id"] == operation_id
        response = api.post(f"{action_url}/reconcile{org_query}", headers=ADMIN, json=reason)
        assert response.json()["execution_status"] == "PENDING"
        assert adapter.submissions == []

        change_pause(api, "pause")
        response = api.post(f"{action_url}/replay{org_query}", headers=ADMIN, json=reason)
        assert response.status_code == 409
        assert response.json()["detail"] == "ORGANIZATION_PAUSED"
        change_pause(api, "resume")
        with monkeypatch.context() as patch:
            patch.setattr(adapter, "supports_recovery_replay", False)
            response = api.post(f"{action_url}/replay{org_query}", headers=ADMIN, json=reason)
            assert response.status_code == 409
            assert response.json()["detail"] == "DOWNSTREAM_REPLAY_UNAVAILABLE"
        assert adapter.submissions == []

        posted = api.post(f"{action_url}/replay{org_query}", headers=ADMIN, json=reason).json()
        assert posted["execution_status"] == "SUCCEEDED"
        assert api.get(holds + org_query, headers=ADMIN).json() == []
        assert api.post("/api/v1/execute", json=refund_payload()).json() == posted
        assert api.post(f"{action_url}/replay{org_query}", headers=ADMIN, json=reason).status_code == 404
        assert adapter.submissions == [operation_id]
        audit = api.get(f"/api/v1/audit/records{org_query}", headers=ADMIN).json()
        events = [record["payload"] for record in audit if record["payload"].get("operation_id") == operation_id]
        assert [event["event"] for event in events] == [
            "downstream_refund_reserved", "downstream_refund_recovery_requested",
            "downstream_refund_recovery_requested", "tool_executed",
        ]
        assert [event["action"] for event in events[1:3]] == ["reconcile", "replay"]
        assert all(event["reason"] == reason["reason"] for event in events[1:3])
        assert all(event["operator_id"] == "demo-admin" for event in events[1:])


def test_operator_reconciles_downstream_refund_while_paused(monkeypatch, tmp_path):
    adapter = SimulatedDownstreamRefunds(tmp_path / "downstream.db", lose_response=True)
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    with client() as api:
        assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "PENDING"
        operation_id, = adapter.submissions
        change_pause(api, "pause")
        posted = api.post(
            f"/api/v1/refund-holds/{operation_id}/reconcile?organization_id=demo-org",
            headers=ADMIN, json={"reason": "Check the provider after a timeout"},
        ).json()
        assert posted["execution_status"] == "SUCCEEDED"
        assert adapter.submissions == [operation_id]
        assert api.post("/api/v1/execute", json=refund_payload()).json() == posted


def test_idempotency_key_cannot_return_another_action():
    with client() as test_client:
        assert test_client.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "SUCCEEDED"
        response = test_client.post("/api/v1/execute", json=refund_payload(amount="25.00")).json()
        assert response["reason_codes"] == ["IDEMPOTENCY_CONFLICT"]
        response = test_client.post("/api/v1/execute", json=refund_payload(agent="unauthorized")).json()
        assert response["reason_codes"] == ["IDEMPOTENCY_CONFLICT"]
        assert "execution" not in response


def test_expired_approval_cannot_dispatch(monkeypatch):
    from datetime import timedelta
    from app.models import ApprovalRequest, utcnow

    with client() as test_client:
        payload = refund_payload(agent="approval", amount="150.00")
        approval_id = test_client.post("/api/v1/execute", json=payload).json()["approval_id"]
        url = f"/api/v1/approvals/{approval_id}/approve?organization_id=demo-org"
        assert test_client.post(url, headers=REVIEWER).status_code == 200
        with db.SessionLocal.begin() as session:
            session.get(ApprovalRequest, approval_id).expires_at = utcnow() - timedelta(seconds=1)
        monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Expired approval dispatched"))
        assert test_client.post("/api/v1/execute", json={**payload, "approval_id": approval_id}).json()["reason_codes"] == ["INVALID_APPROVAL"]


def test_verification_requires_valid_tenant_credentials():
    with client() as test_client:
        payload = refund_payload(organization_id="another-tenant")
        response = test_client.post("/api/v1/verify", json=payload, headers={
            "Authorization": "Bearer demo-permitted-key-123456",
        })
        assert response.status_code == 401
        assert test_client.get("/api/v1/metrics?organization_id=another-tenant", headers=ADMIN).status_code == 401


def test_rotation_invalidates_credentials_and_approval_then_disable_revokes_access():
    with client() as api:
        agent_url = "/api/v1/agents/agent-approval"
        tenant = {"organization_id": "demo-org"}
        action = refund_payload(agent="approval", amount="150.00")
        pending = api.post("/api/v1/execute", json=action).json()
        review_url = f"/api/v1/approvals/{pending['approval_id']}/approve"
        assert api.post(review_url, params=tenant, headers=REVIEWER).status_code == 200
        assert api.post(f"{agent_url}/rotate", params=tenant, headers=REVIEWER).status_code == 401
        rotated = api.post(f"{agent_url}/rotate", params=tenant, headers=ADMIN)
        assert rotated.status_code == 200
        assert rotated.headers["Cache-Control"] == "no-store"
        key = rotated.json()["credential"]
        listed = api.get("/api/v1/agents", params=tenant, headers=ADMIN)
        assert listed.status_code == 200
        assert "credential" not in listed.text
        assert api.post("/api/v1/execute", json=action).json()["reason_codes"] == ["INVALID_CREDENTIAL"]
        action["credential"] = key
        stale = api.post("/api/v1/execute", json={**action, "approval_id": pending["approval_id"]})
        assert stale.json()["reason_codes"] == ["INVALID_APPROVAL"]
        assert api.post("/api/v1/execute", json=action).json()["decision"] == "REQUIRE_APPROVAL"
        disabled = api.post(f"{agent_url}/disable", params=tenant, headers=ADMIN)
        assert disabled.status_code == 200 and disabled.json()["active"] is False
        assert api.post("/api/v1/execute", json=action).json()["reason_codes"] == ["INVALID_CREDENTIAL"]
        assert api.post(f"{agent_url}/rotate", params=tenant, headers=ADMIN).status_code == 409


def test_policy_publication_is_versioned_and_invalidates_previous_approval(monkeypatch):
    with client() as api:
        tenant = {"organization_id": "demo-org"}
        policy_url = "/api/v1/agents/agent-approval/policies"
        action = refund_payload(agent="approval", amount="150.00")
        approval_id = api.post("/api/v1/execute", json=action).json()["approval_id"]
        assert api.post(f"/api/v1/approvals/{approval_id}/approve", params=tenant, headers=REVIEWER).status_code == 200
        publication = {"version": "approval-v2", "rules": {
            "allow_tools": ["issue_refund"], "deny_tools": [], "daily_limit": "250",
            "approval_threshold": "200",
        }}
        assert api.post(policy_url, params=tenant, headers=REVIEWER, json=publication).status_code == 401
        assert api.post(policy_url, params=tenant, headers=ADMIN, json=publication).status_code == 201
        assert api.post(policy_url, params=tenant, headers=ADMIN, json=publication).status_code == 409
        versions = api.get(policy_url, params=tenant, headers=ADMIN).json()
        assert [(version["version"], version["active"]) for version in versions] == [
            ("approval-v2", True), ("demo-approval-v1", False),
        ]
        monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Stale approval dispatched"))
        stale = api.post("/api/v1/execute", json={**action, "approval_id": approval_id})
        assert stale.json()["reason_codes"] == ["INVALID_APPROVAL"]


@pytest.mark.parametrize("downstream", [False, True])
def test_approval_audit_links_request_review_and_execution_once(monkeypatch, tmp_path, downstream):
    if downstream:
        adapter = SimulatedDownstreamRefunds(tmp_path / "ledger.db", lose_response=True)
        monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    action = refund_payload(agent="approval", amount="150.00")
    tenant = {"organization_id": "demo-org"}
    with client() as api:
        key = api.post("/api/v1/execute", json=action).json()["approval_id"]
        url = f"/api/v1/approvals/{key}"
        details = api.get(url, params=tenant, headers=REVIEWER).json()
        assert (details["tool_version"], details["side_effect"], details["approval_reason"]) == (
            "1", "financial", "HUMAN_APPROVAL_REQUIRED")
        assert api.post(url + "/approve", params=tenant, headers=REVIEWER,
                        json={"comment": "private review note"}).status_code == 200
        approved = {**action, "approval_id": key}
        if downstream:
            assert api.post("/api/v1/execute", json=approved).json()["execution_status"] == "PENDING"
        posted = api.post("/api/v1/execute", json=approved).json()
        assert posted["execution_status"] == "SUCCEEDED"
        assert api.post("/api/v1/execute", json=approved).json() == posted
        audit = api.get("/api/v1/audit/records", params=tenant, headers=ADMIN)
        for value in (action["credential"], action["session_id"], action["idempotency_key"], "ORDER-1024",
                      "private review note", "action_fingerprint"):
            assert value not in audit.text
        events = [row["payload"] for row in audit.json()]
        requested, reviewed, consumed = [e for e in events if e.get("approval_id") == key]
        assert requested["event"] == "approval_requested" and requested["approval_reason"] == details["approval_reason"]
        assert reviewed["event"] == "approval_approved" and "operator_id" not in reviewed  # Shared demo token.
        assert consumed["event"] == "approval_consumed"
        blocked, = [e for e in events if e["event"] == "execution_blocked"]
        assert blocked["decision_id"] == requested["decision_id"]
        executed, = [e for e in events if e["event"] == "tool_executed"]
        assert executed["decision_id"] == consumed["decision_id"]
        assert executed["execution_id"] == posted["execution_id"]
        decisions = [e for e in events if e["event"] == "verification"]
        assert [d["decision_id"] for d in decisions] == [requested["decision_id"], consumed["decision_id"]]
        assert all(d["tool_version"] == "1" and d["side_effect"] == "financial"
                   and d["policy_version"] == details["policy_version"] for d in decisions)
        assert api.get("/api/v1/audit/verify", params=tenant, headers=ADMIN).json()["valid"]


def test_approval_consumption_requires_audit_and_allows_retry_after_rollback(monkeypatch):
    from app import gateway
    from app.models import ApprovalRequest, ExecutionRecord

    append = gateway.append_audit

    def fail_consumption(session, org, payload):
        if payload["event"] == "approval_consumed":
            raise RuntimeError("audit unavailable")
        return append(session, org, payload)

    with client() as api:
        action = refund_payload(agent="approval", amount="150.00")
        key = api.post("/api/v1/execute", json=action).json()["approval_id"]
        assert api.post(f"/api/v1/approvals/{key}/approve?organization_id=demo-org", headers=REVIEWER).status_code == 200
        approved = {**action, "approval_id": key}
        with monkeypatch.context() as patch:
            patch.setattr(gateway, "append_audit", fail_consumption)
            with pytest.raises(RuntimeError, match="audit unavailable"):
                api.post("/api/v1/execute", json=approved)
        with db.SessionLocal() as session:
            assert session.get(ApprovalRequest, key).consumed_at is None
            assert session.query(ExecutionRecord).count() == 0
        assert api.post("/api/v1/execute", json=approved).json()["execution_status"] == "SUCCEEDED"


@pytest.mark.parametrize(("field", "value"), [
    ("tool_version", None), ("side_effect", "read_only"), ("approval_reason", "EFFECT_APPROVAL_REQUIRED"),
    ("policy_version", "stale"), ("agent_id", "other"), ("session_id", "other"),
    ("tool_name", "other"), ("action_parameters", {"order_id": "other", "amount": "150.00"}),
])
def test_approval_context_must_match_even_with_original_fingerprint(field, value):
    from app.models import ApprovalRequest

    with client() as api:
        action = refund_payload(agent="approval", amount="150.00")
        key = api.post("/api/v1/execute", json=action).json()["approval_id"]
        assert api.post(f"/api/v1/approvals/{key}/approve?organization_id=demo-org", headers=REVIEWER).status_code == 200
        with db.SessionLocal.begin() as session:
            setattr(session.get(ApprovalRequest, key), field, value)
        result = api.post("/api/v1/execute", json={**action, "approval_id": key}).json()
        assert result["reason_codes"] == ["INVALID_APPROVAL"]
        events = [row["payload"] for row in api.get(
            "/api/v1/audit/records?organization_id=demo-org", headers=ADMIN).json()]
        assert events[-1] == {"event": "execution_blocked", "reason": "INVALID_APPROVAL",
                              "decision_id": events[-2]["decision_id"]}
        with db.SessionLocal() as session:
            assert session.get(ApprovalRequest, key).consumed_at is None


@pytest.mark.parametrize("intact", [True, False])
def test_legacy_approval_requires_original_binding(intact):
    from app.models import ApprovalRequest

    with client() as api:
        action = refund_payload(agent="approval", amount="150.00")
        key = api.post("/api/v1/execute", json=action).json()["approval_id"]
        with db.SessionLocal.begin() as session:
            old = session.get(ApprovalRequest, key)
            old.tool_version = old.side_effect = old.approval_reason = None
            if not intact:
                old.action_fingerprint = "0" * 64
        assert api.post(f"/api/v1/approvals/{key}/approve?organization_id=demo-org", headers=REVIEWER).status_code == 200
        result = api.post("/api/v1/execute", json={**action, "approval_id": key}).json()
        assert result["execution_status"] == ("SUCCEEDED" if intact else "BLOCKED")
        with db.SessionLocal() as session:
            assert (session.get(ApprovalRequest, key).consumed_at is not None) == intact


def test_reviewer_can_reject_with_comment_and_cannot_overwrite_decision(monkeypatch):
    with client() as api:
        tenant = {"organization_id": "demo-org"}
        action = refund_payload(agent="approval", amount="150.00")
        approval_id = api.post("/api/v1/execute", json=action).json()["approval_id"]
        url = f"/api/v1/approvals/{approval_id}"
        assert api.get("/api/v1/approvals", params=tenant, headers=ADMIN).status_code == 401
        pending = {**tenant, "pending_only": True}
        queue = api.get("/api/v1/approvals", params=pending, headers=REVIEWER)
        assert [request["id"] for request in queue.json()] == [approval_id]
        rejected = api.post(f"{url}/reject", params=tenant, headers=REVIEWER, json={"comment": "Needs documentation"})
        assert rejected.status_code == 200
        assert api.post(f"{url}/approve", params=tenant, headers=REVIEWER).status_code == 404
        assert api.get("/api/v1/approvals", params=pending, headers=REVIEWER).json() == []
        history = api.get("/api/v1/approvals", params=tenant, headers=REVIEWER).json()
        assert history[0]["status"] == "REJECTED"
        assert history[0]["comment"] == "Needs documentation"
        assert history[0]["parameters"] == action["parameters"]
        details = api.get(url, params=tenant, headers=REVIEWER).json()
        assert details["policy_rules"]["approval_threshold"] == "100.00"
        monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Rejected action dispatched"))
        assert api.post("/api/v1/execute", json={**action, "approval_id": approval_id}).json()["reason_codes"] == ["INVALID_APPROVAL"]


def test_policy_preview_writes_no_audit_or_execution_data(monkeypatch):
    from app.models import ApprovalRequest, AuditRecord, ExecutionRecord, VerificationDecision

    with client() as api:
        change_pause(api, "pause")
        monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Preview dispatched"))
        response = api.post(
            "/api/v1/agents/agent-permitted/policies/preview?organization_id=demo-org",
            headers=ADMIN,
            json={"tool": "issue_refund", "parameters": {"order_id": "ORDER-1024", "amount": "150.00"},
                  "rules": {"allow_tools": ["issue_refund"], "deny_tools": [],
                            "approval_threshold": "100", "daily_limit": "200"}},
        )
        assert response.status_code == 200
        assert response.json()["decision"] == "REQUIRE_APPROVAL"
        with db.SessionLocal() as session:
            for model in (ApprovalRequest, ExecutionRecord, VerificationDecision):
                assert session.query(model).count() == 0
            assert session.query(AuditRecord).count() == 1  # The pause transition only.


def test_admin_audit_pagination_returns_redacted_events():
    with client() as api:
        action = refund_payload()
        assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
        url = "/api/v1/audit/records?organization_id=demo-org&limit=1"
        assert api.get(url, headers=REVIEWER).status_code == 401
        first = api.get(url, headers=ADMIN).json()
        second_response = api.get(f"{url}&after_sequence={first[0]['sequence']}", headers=ADMIN)
        second = second_response.json()
        assert len(first) == len(second) == 1
        assert second[0]["previous_hash"] == first[0]["record_hash"]
        assert first[0]["payload"]["event"] == "verification"
        assert second[0]["payload"]["event"] == "tool_executed"
        assert action["credential"] not in second_response.text
        assert api.get(f"{url}&event=tool_executed", headers=ADMIN).json() == second
        assert api.get(f"{url}&event=tool_executed&after_sequence={second[0]['sequence']}", headers=ADMIN).json() == []


def test_credential_audit_preserves_grants_across_rotations_without_secrets():
    from datetime import datetime

    tenant = {"organization_id": "demo-org"}
    initial = "private-registration-fixture"
    with client() as api:
        agent = api.post("/api/v1/agents", headers=ADMIN, json={
            **tenant, "name": "Dry runs", "credential": initial,
            "credential_options": {"scopes": ["simulate"], "expires_in_hours": 1},
        }).json()
        path = f"/api/v1/agents/{agent['id']}"
        status = api.get(path + "/credential-status", params=tenant, headers=ADMIN).json()
        first = api.post(path + "/rotate", params=tenant, headers=ADMIN).json()
        second = api.post(path + "/rotate", params=tenant, headers=ADMIN, json={"scopes": ["verify"]}).json()
        records = "/api/v1/audit/records"
        assert api.get(records, params=tenant, headers=REVIEWER).status_code == 401
        audit = api.get(records, params=tenant, headers=ADMIN)
        for secret in (initial, first["credential"], second["credential"], "credential_hash"):
            assert secret not in audit.text
        registered, rotated, latest = [
            row["payload"] for row in audit.json() if row["payload"].get("agent_id") == agent["id"]
        ]
        assert registered == {"event": "agent_registered", "agent_id": agent["id"], "grant": rotated["previous_grant"]}
        assert registered["grant"]["scopes"] == ["simulate"]
        assert latest["previous_grant"] == rotated["grant"]
        assert rotated["grant"]["scopes"] == ["execute", "verify"]
        assert latest["grant"]["scopes"] == ["verify"]
        for event, issued in ((registered, status), (rotated, first), (latest, second)):
            assert set(event["grant"]) == {"scopes", "expires_at"}
            assert datetime.fromisoformat(event["grant"]["expires_at"]) == datetime.fromisoformat(issued["expires_at"])
        assert api.get("/api/v1/audit/verify", params=tenant, headers=ADMIN).json()["valid"]


def test_credential_status_is_private_tenant_scoped_and_tracks_grant_lifecycle(monkeypatch):
    from datetime import datetime, timezone
    from app import management

    path = "/api/v1/agents/agent-permitted/credential-status?organization_id=demo-org"
    with client() as api:
        assert api.get(path).status_code == 401
        assert api.get(path, headers=REVIEWER).status_code == 401
        assert api.get(path.replace("demo-org", "other-org"), headers=ADMIN).status_code == 401
        assert api.get(path.replace("agent-permitted", "missing"), headers=ADMIN).status_code == 404
        legacy = api.get(path, headers=ADMIN)
        assert legacy.headers["cache-control"] == "no-store"
        assert legacy.json() == {
            "status": "LEGACY", "scopes": None, "expires_at": None, "checked_at": legacy.json()["checked_at"],
        }
        rotated = api.post(path.replace("credential-status", "rotate"), headers=ADMIN,
                           json={"scopes": ["simulate"], "expires_in_hours": 1}).json()
        active = api.get(path, headers=ADMIN)
        assert set(active.json()) == {"status", "scopes", "expires_at", "checked_at"}
        assert rotated["credential"] not in active.text
        assert active.json()["status"] == "ACTIVE"
        assert active.json()["scopes"] == ["simulate"]
        rotations = api.get("/api/v1/audit/records?organization_id=demo-org&event=agent_credential_rotated",
                            headers=ADMIN).json()
        assert rotations[-1]["payload"]["previous_grant"] is None
        expiry = datetime.fromisoformat(active.json()["expires_at"])
        assert expiry.tzinfo == timezone.utc and expiry == datetime.fromisoformat(rotated["expires_at"])
        assert datetime.fromisoformat(active.json()["checked_at"]) < expiry
        monkeypatch.setattr(management, "utcnow", lambda: expiry)
        assert api.get(path, headers=ADMIN).json()["status"] == "EXPIRED"
        assert api.post(path.replace("credential-status", "disable"), headers=ADMIN).status_code == 200
        assert api.get(path, headers=ADMIN).json()["status"] == "DISABLED"


def test_simulation_only_rotation_blocks_verification_execution_and_cached_retries():
    from app.models import CredentialGrant, VerificationDecision, utcnow

    with client() as api:
        original = refund_payload()
        assert api.post("/api/v1/execute", json=original).json()["execution_status"] == "SUCCEEDED"
        rotated = api.post(
            "/api/v1/agents/agent-permitted/rotate?organization_id=demo-org",
            headers=ADMIN, json={"scopes": ["simulate"], "expires_in_hours": 1},
        ).json()
        assert rotated["scopes"] == ["simulate"]
        headers = {"Authorization": "Bearer " + rotated["credential"]}
        action = refund_payload(credential=rotated["credential"])
        payload = {k: v for k, v in action.items() if k not in {"credential", "idempotency_key"}}
        with db.SessionLocal() as session:
            before = session.query(VerificationDecision).count()
        result = api.post("/api/v1/simulate", json=payload, headers=headers).json()
        assert (result["mode"], result["decision"]) == ("SIMULATION", "ALLOW")
        assert api.post("/api/v1/verify", json=payload, headers=headers).status_code == 401
        for request in (action, refund_payload(credential=rotated["credential"], idempotency_key="new")):
            denied = api.post("/api/v1/execute", json=request).json()
            assert denied["reason_codes"] == ["INVALID_CREDENTIAL"]
            assert "execution" not in denied
        with db.SessionLocal.begin() as session:
            assert session.query(VerificationDecision).count() == before
            session.get(CredentialGrant, "agent-permitted").expires_at = utcnow()
        assert api.post("/api/v1/simulate", json=payload, headers=headers).status_code == 401


def test_registered_simulation_only_agent_can_check_lookup_policy_without_reading():
    with client() as api:
        credential = "simulation-fixture-key"
        agent = api.post("/api/v1/agents", headers=ADMIN, json={
            "organization_id": "demo-org", "name": "Dry runs", "credential": credential,
            "credential_options": {"scopes": ["simulate"]},
        }).json()
        headers = {"Authorization": "Bearer " + credential}
        request = {
            "organization_id": "demo-org", "agent_id": agent["id"], "session_id": "session-1",
            "tool_name": "get_order_status", "parameters": {"order_id": "ORDER-1024"},
        }
        result = api.post("/api/v1/simulate", json=request, headers=headers).json()
        assert (result["mode"], result["decision"]) == ("SIMULATION", "BLOCK")
        assert api.post("/api/v1/verify", json=request, headers=headers).status_code == 401
        action = {**request, "credential": credential, "idempotency_key": "read"}
        assert api.post("/api/v1/execute", json=action).json()["reason_codes"] == ["INVALID_CREDENTIAL"]


def test_credential_scope_and_expiration_gate_both_routes(monkeypatch):
    from app.models import CredentialGrant, utcnow

    with client() as api:
        monkeypatch.setattr(main_module._environment, "execute_refund",
                            lambda *_: pytest.fail("Out-of-scope credential dispatched"))
        rotated = api.post(
            "/api/v1/agents/agent-permitted/rotate?organization_id=demo-org",
            headers=ADMIN, json={"scopes": ["verify"], "expires_in_hours": 1},
        )
        assert rotated.status_code == 200
        assert rotated.json()["scopes"] == ["verify"]
        action = refund_payload(credential=rotated.json()["credential"])
        headers = {"Authorization": f"Bearer {action['credential']}"}
        assert api.post("/api/v1/simulate", json=action, headers=headers).json()["decision"] == "ALLOW"
        assert api.post("/api/v1/verify", json=action, headers=headers).json()["decision"] == "ALLOW"
        assert api.post("/api/v1/execute", json=action).json()["reason_codes"] == ["INVALID_CREDENTIAL"]
        with db.SessionLocal.begin() as session:
            session.get(CredentialGrant, "agent-permitted").expires_at = utcnow()
        assert api.post("/api/v1/verify", json=action, headers=headers).status_code == 401
        assert api.post("/api/v1/simulate", json=action, headers=headers).status_code == 401


def test_expired_execute_credential_cannot_retrieve_cached_result():
    from app.models import CredentialGrant, utcnow

    with client() as api:
        rotated = api.post(
            "/api/v1/agents/agent-permitted/rotate?organization_id=demo-org",
            headers=ADMIN, json={"scopes": ["execute"]},
        )
        assert rotated.status_code == 200
        action = refund_payload(credential=rotated.json()["credential"])
        headers = {"Authorization": "Bearer " + action["credential"]}
        assert api.post("/api/v1/simulate", json=action, headers=headers).status_code == 401
        assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
        with db.SessionLocal.begin() as session:
            session.get(CredentialGrant, "agent-permitted").expires_at = utcnow()
        response = api.post("/api/v1/execute", json=action).json()
        assert response["reason_codes"] == ["INVALID_CREDENTIAL"]
        assert "execution" not in response


def test_agent_credential_filters_apply_before_pagination_and_exclude_disabled_agents(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app import management
    from app.models import Agent, CredentialGrant, Organization

    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(management, "utcnow", lambda: now)
    with client() as api:
        with db.SessionLocal.begin() as session:
            session.add(Organization(id="other-org", name="Another organization"))
            session.flush()
            for name, seconds in [
                ("past", -1), ("boundary", 0), ("soon", 1), ("tomorrow", 86400), ("later", 86401),
                ("inactive", -1), ("disabled", 1), ("foreign", 1), ("legacy", None), ("disabled-legacy", None),
            ]:
                session.add(Agent(
                    id=name, name=name, organization_id="other-org" if name == "foreign" else "demo-org",
                    credential_hash="private-hash", active=name != "inactive",
                    disabled_at=now if name.startswith("disabled") else None,
                ))
                session.flush()
                if seconds is not None:
                    session.add(CredentialGrant(agent_id=name, scopes=["simulate"],
                                                expires_at=now + timedelta(seconds=seconds)))

        path = "/api/v1/agents?organization_id=demo-org"

        def ids(status, **paging):
            response = api.get("/api/v1/agents", headers=ADMIN, params={
                "organization_id": "demo-org", "credential_status": status, **paging,
            })
            assert response.status_code == 200
            assert "private-hash" not in response.text
            return [agent["id"] for agent in response.json()]

        assert ids("expired") == ["boundary", "past"]
        assert ids("expiring") == ["soon", "tomorrow"]
        assert ids("expiring", limit=1, offset=1) == ["tomorrow"]
        assert "legacy" in ids("legacy") and "disabled-legacy" not in ids("legacy")
        assert "inactive" in {row["id"] for row in api.get(path, headers=ADMIN).json()}
        assert api.get(path + "&credential_status=invalid", headers=ADMIN).status_code == 422
        assert api.get(path + "&credential_status=expired", headers=REVIEWER).status_code == 401


def test_admin_can_page_agent_activity_without_exposing_credentials_or_other_agents():
    with client() as api:
        tenant = {"organization_id": "demo-org"}
        action = refund_payload(agent="approval", amount="150.00")
        pending = api.post("/api/v1/execute", json=action).json()
        approval_id = pending["approval_id"]
        assert api.post(f"/api/v1/approvals/{approval_id}/approve", params=tenant, headers=REVIEWER).status_code == 200
        assert api.post("/api/v1/execute", json={**action, "approval_id": approval_id}).json()["execution_status"] == "SUCCEEDED"
        assert api.post("/api/v1/execute", json=refund_payload(agent="unauthorized")).json()["decision"] == "BLOCK"
        rotated = api.post("/api/v1/agents/agent-approval/rotate", params=tenant, headers=ADMIN).json()
        url = "/api/v1/agents/agent-approval/activity"
        assert api.get(url, params=tenant, headers=REVIEWER).status_code == 401
        assert api.get(url, params={"organization_id": "other"}, headers=ADMIN).status_code == 401
        first = api.get(url, params={**tenant, "limit": 2}, headers=ADMIN)
        second = api.get(url, params={**tenant, "limit": 3, "offset": 2}, headers=ADMIN)
        assert first.status_code == second.status_code == 200
        history = first.json() + second.json()
        assert [item["kind"] for item in history] == [
            "credential", "execution", "verification", "approval", "verification",
        ]
        assert history[3]["id"] == approval_id and history[3]["outcome"] == "APPROVED"
        assert len({item["id"] for item in history}) == 5
        assert rotated["credential"] not in first.text + second.text
        assert "parameters" not in first.text + second.text

        def filtered(**filters):
            response = api.get(url, params={**tenant, **filters}, headers=ADMIN)
            assert response.status_code == 200
            return response.json()

        assert filtered(kind="credential") == history[:1]
        assert filtered(kind="approval", tool_name="issue_refund") == [history[3]]
        assert filtered(kind="execution") == [history[1]]
        assert filtered(tool_name="issue_refund") == history[1:]
        assert filtered(kind="verification", tool_name="issue_refund", offset=1, limit=1) == [history[4]]
        assert filtered(kind="credential", tool_name="issue_refund") == []
        assert filtered(tool_name="get_order_status") == []
        for invalid in ({"kind": "other"}, {"tool_name": ""}, {"tool_name": "x" * 201}):
            assert api.get(url, params={**tenant, **invalid}, headers=ADMIN).status_code == 422
        assert api.get(url, params={**tenant, "kind": "execution"}, headers=REVIEWER).status_code == 401


DEMO_CONTROLS = "/api/v1/organizations/demo-org"
TOOLS = f"{DEMO_CONTROLS}/tools"


def test_tool_management_is_tenant_scoped_and_requires_admin():
    from app.models import RegisteredTool

    with client() as api:
        with db.SessionLocal.begin() as session:
            main_module.create_organization(session, "other", "Other")
            session.add(RegisteredTool(id="foreign", organization_id="other", name="issue_refund"))
        snapshot = api.get(TOOLS, headers=ADMIN).json()
        tool, = snapshot["tools"]
        assert snapshot["organization_id"] == "demo-org" and snapshot["version"] == 1
        assert tool == {"id": tool["id"], "name": "issue_refund", "tool_version": "1",
                        "permission": "issue_refund", "side_effect": "financial", "active": True, "supported": True}
        change = {"registration_id": tool["id"], "tool_version": "1", "expected_version": 1,
                  "active": False, "reason": "Review refunds"}
        for headers in ({}, REVIEWER, {"Authorization": "Bearer demo-permitted-key-123456"}):
            assert api.get(TOOLS, headers=headers).status_code == 401
            assert api.put(TOOLS, headers=headers, json=change).status_code == 401
        other = "/api/v1/organizations/other/tools"
        assert api.get(other, headers=ADMIN).status_code == 401
        assert api.put(other, headers=ADMIN, json=change).status_code == 401
        assert api.put(TOOLS, headers=ADMIN, json={**change, "registration_id": "foreign"}).status_code == 404
        for invalid in ({"reason": " "}, {"active": "false"}, {"expected_version": True}, {"adapter": "other"}):
            assert api.put(TOOLS, headers=ADMIN, json={**change, **invalid}).status_code == 422
        assert api.put(TOOLS, headers=ADMIN, json={**change, "tool_version": "2"}).status_code == 409
        assert api.get(TOOLS, headers=ADMIN).json() == snapshot


def test_tool_management_blocks_new_actions_rejects_stale_edits_and_invalidates_approvals():
    with client() as api:
        action = refund_payload(agent="approval", amount="150.00")
        key = api.post("/api/v1/execute", json=action).json()["approval_id"]
        assert api.post(f"/api/v1/approvals/{key}/approve?organization_id=demo-org", headers=REVIEWER).status_code == 200
        tool, = api.get(TOOLS, headers=ADMIN).json()["tools"]
        change = {"registration_id": tool["id"], "tool_version": "1", "expected_version": 1,
                  "active": False, "reason": "Review refunds"}
        disabled = api.put(TOOLS, headers=ADMIN, json=change).json()
        assert disabled["version"] == 2 and not disabled["tools"][0]["active"]
        assert api.put(TOOLS, headers=ADMIN, json={**change, "active": True}).status_code == 409
        change["expected_version"] = 2
        assert api.put(TOOLS, headers=ADMIN, json=change).json() == disabled
        retry = {**action, "approval_id": key}
        assert api.post("/api/v1/execute", json=retry).json()["reason_codes"] == ["UNREGISTERED_TOOL"]
        enabled = api.put(TOOLS, headers=ADMIN, json={**change, "active": True}).json()
        assert enabled["version"] == 3 and enabled["tools"][0]["active"]
        assert api.post("/api/v1/execute", json=retry).json()["reason_codes"] == ["INVALID_APPROVAL"]
        tenant = {"organization_id": "demo-org"}
        records = api.get("/api/v1/audit/records", headers=ADMIN, params={**tenant, "event": "tool_registration_changed"})
        events = [row["payload"] for row in records.json()]
        assert [(e["previous_active"], e["active"], e["version"]) for e in events] == [(True, False, 2), (False, True, 3)]
        assert all(e["reason"] == change["reason"] and e["operator_id"] == "demo-admin" for e in events)
        assert api.get("/api/v1/audit/verify", headers=ADMIN, params=tenant).json()["valid"]


def test_tool_management_unknown_contract_and_transaction_rollback(monkeypatch):
    from app import management
    from app.models import RegisteredTool

    with client() as api:
        with db.SessionLocal.begin() as session:
            session.query(RegisteredTool).one().version = "99"
        snapshot = api.get(TOOLS, headers=ADMIN).json()
        tool, = snapshot["tools"]
        assert not tool["supported"] and tool["permission"] is None and tool["side_effect"] is None
        change = {"registration_id": tool["id"], "tool_version": "99", "expected_version": 1,
                  "active": False, "reason": "Unsupported version"}

        def fail_audit(*args, **kwargs):
            raise RuntimeError("audit unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(management, "append_audit", fail_audit)
            with pytest.raises(RuntimeError, match="audit unavailable"):
                api.put(TOOLS, headers=ADMIN, json=change)
        assert api.get(TOOLS, headers=ADMIN).json() == snapshot
        assert api.put(TOOLS, headers=ADMIN, json=change).status_code == 200
        assert api.put(TOOLS, headers=ADMIN, json={**change, "expected_version": 2, "active": True}).status_code == 409


def test_task_verification_uses_scoped_execution_evidence():
    from app.models import ExecutionRecord

    url = "/api/v1/task-contracts/synthetic-refund/versions/1/verify"
    tenant = {"organization_id": "demo-org"}
    with client() as api:
        action = refund_payload()
        execution = api.post("/api/v1/execute", json=action).json()
        assert execution["execution_status"] == "SUCCEEDED"
        assert api.post("/api/v1/execute", json=action).json() == execution
        execution_id = execution["execution_id"]
        task = {
            "agent_id": action["agent_id"],
            "expected_outcome": {"order_id": "ORDER-1024", "amount": "50.0"},
            "evidence_reference": {"execution_id": execution_id},
        }

        def verify(payload):
            response = api.post(url, params=tenant, headers=ADMIN, json=payload)
            assert response.status_code == 200
            return response.json()

        audit_url = "/api/v1/audit/records"
        audit_before = api.get(audit_url, params=tenant, headers=ADMIN).json()
        assert verify(task) == {
            "contract_id": "synthetic-refund", "version": 1,
            "status": "VERIFIED", "reason_code": "EVIDENCE_MATCHED",
        }
        for outcome in ({"order_id": "ORDER-2000", "amount": "50"}, {"order_id": "ORDER-1024", "amount": "50.01"}):
            assert verify({**task, "expected_outcome": outcome})["reason_code"] == "OUTCOME_MISMATCH"
        assert verify({**task, "agent_id": "agent-approval"})["reason_code"] == "EVIDENCE_NOT_FOUND"
        assert verify({**task, "evidence_reference": {"execution_id": str(uuid4())}})["reason_code"] == "EVIDENCE_NOT_FOUND"
        assert api.post(url, params=tenant, headers=REVIEWER, json=task).status_code == 401
        assert api.post(url, params={"organization_id": "other"}, headers=ADMIN, json=task).status_code == 401
        assert api.post(url.replace("/1/", "/2/"), params=tenant, headers=ADMIN, json=task).status_code == 404
        assert api.post(url, params=tenant, headers=ADMIN, json={
            **task, "evidence_reference": {"execution_id": execution_id, "status": "SUCCEEDED"},
        }).status_code == 422
        assert api.post(url, params=tenant, headers=ADMIN, json={**task, "agent_id": "agent\x00"}).status_code == 422
        assert api.get(audit_url, params=tenant, headers=ADMIN).json() == audit_before

        failed = api.post("/api/v1/execute", json=refund_payload(
            amount="50.00", idempotency_key="failed",
            parameters={"order_id": "ORDER-2000", "amount": "50.00"},
        )).json()
        assert failed["execution_status"] == "FAILED"
        assert verify({**task, "evidence_reference": {
            "execution_id": failed["execution_id"],
        }})["reason_code"] == "EXECUTION_NOT_SUCCESSFUL"

        with db.SessionLocal.begin() as session:
            record = session.get(ExecutionRecord, execution_id)
            record.result = record.result["tool_result"]
        assert verify(task)["status"] == "VERIFIED"
        with db.SessionLocal.begin() as session:
            record = session.get(ExecutionRecord, execution_id)
            record.result = {"tool_result": {"status": "SUCCEEDED", "order_id": "ORDER-1024", "amount": "NaN"}}
        assert verify(task)["reason_code"] == "INVALID_EVIDENCE"
        with db.SessionLocal.begin() as session:
            record = session.get(ExecutionRecord, execution_id)
            record.organization_id = "other"
        assert verify(task)["reason_code"] == "EVIDENCE_NOT_FOUND"


def test_effect_policy_controls_preview_approval_and_retries(monkeypatch):
    from unittest.mock import Mock
    from app.models import ApprovalRequest

    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    path = "/api/v1/agents/agent-permitted/policies"
    tenant = {"organization_id": "demo-org"}
    action = refund_payload(amount="5.00")
    rules = {"allow_tools": ["issue_refund"], "deny_tools": [], "daily_limit": "200.00",
             "approval_threshold": "100.00", "effect_rules": {"financial": "REQUIRE_APPROVAL"}}
    with client() as api:
        def publish(version, effect):
            return api.post(path, params=tenant, headers=ADMIN, json={
                "version": version, "rules": {**rules, "effect_rules": {"financial": effect}},
            })

        assert publish("invalid", "ALLOW").status_code == 422
        preview = api.post(f"{path}/preview", params=tenant, headers=ADMIN, json={
            "tool": action["tool_name"], "parameters": action["parameters"], "rules": rules,
        })
        assert preview.json()["reason_codes"] == ["EFFECT_APPROVAL_REQUIRED"]
        published = publish("review", "REQUIRE_APPROVAL")
        assert published.status_code == 201
        assert published.json()["rules"]["effect_rules"] == rules["effect_rules"]
        auth = {"Authorization": "Bearer " + action["credential"]}
        simulated = api.post("/api/v1/simulate", headers=auth, json=action).json()
        assert simulated["policy_version"] == "review"
        assert simulated["reason_codes"] == ["EFFECT_APPROVAL_REQUIRED"]
        assert api.post("/api/v1/verify", headers=auth, json=action).json()["decision"] == "REQUIRE_APPROVAL"
        with db.SessionLocal() as session:
            assert session.query(ApprovalRequest).count() == 0

        def approve(payload):
            pending = api.post("/api/v1/execute", json=payload).json()
            assert pending["decision"] == "REQUIRE_APPROVAL"
            key = pending["approval_id"]
            details = api.get(f"/api/v1/approvals/{key}", params=tenant, headers=REVIEWER).json()
            assert details["approval_reason"] == "EFFECT_APPROVAL_REQUIRED"
            assert api.post(f"/api/v1/approvals/{key}/approve", params=tenant, headers=REVIEWER).status_code == 200
            return {**payload, "approval_id": key}

        approved = approve(action)
        dispatch.assert_not_called()
        assert api.post("/api/v1/execute", json=approved).json()["execution_status"] == "SUCCEEDED"
        second = approve(refund_payload(amount="6.00", idempotency_key="second"))
        assert publish("freeze", "BLOCK").status_code == 201
        assert api.post("/api/v1/execute", json=second).json()["reason_codes"] == ["EXPLICIT_EFFECT_DENY"]
        assert api.post("/api/v1/execute", json=approved).json()["execution_status"] == "SUCCEEDED"
        dispatch.assert_called_once()


def test_published_order_permissions_apply_to_preview_verification_and_dispatch(monkeypatch):
    from unittest.mock import Mock

    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    policy = "/api/v1/agents/agent-permitted/policies"
    tenant = {"organization_id": "demo-org"}
    rules = {
        "allow_tools": ["issue_refund"], "deny_tools": [], "daily_limit": "500.00",
        "approval_threshold": "100.00", "allow_orders": ["ORDER-2000"],
    }
    with client() as api:
        action = refund_payload(amount="10.00")
        preview = api.post(f"{policy}/preview", params=tenant, headers=ADMIN, json={
            "tool": "issue_refund", "parameters": action["parameters"], "rules": rules,
        })
        assert preview.json()["reason_codes"] == ["UNAUTHORIZED_RESOURCE"]
        invalid = api.post(policy, params=tenant, headers=ADMIN, json={
            "version": "orders-v1", "rules": {**rules, "allow_orders": ["ORDER-*"]},
        })
        assert invalid.status_code == 422
        published = api.post(policy, params=tenant, headers=ADMIN, json={"version": "orders-v1", "rules": rules})
        assert published.status_code == 201
        credential = action["credential"]
        verify = api.post("/api/v1/verify", headers={"Authorization": f"Bearer {credential}"}, json=action)
        assert verify.json()["reason_codes"] == ["UNAUTHORIZED_RESOURCE"]
        blocked = api.post("/api/v1/execute", json=action)
        assert blocked.json()["reason_codes"] == ["UNAUTHORIZED_RESOURCE"]
        dispatch.assert_not_called()
        assert api.post("/api/v1/execute", json={**action, "target_resource": "ORDER-2000"}).status_code == 422
        dispatch.assert_not_called()
        action["parameters"]["order_id"] = "ORDER-2000"
        assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
        dispatch.assert_called_once()


def change_pause(api, operation, reason="Synthetic incident"):
    response = api.post(f"{DEMO_CONTROLS}/{operation}", headers=ADMIN, json={"reason": reason})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("denial", [
    {"deny_orders": ["ORDER-1024"]},
    {"tool_order_scopes": {"issue_refund": {"deny_orders": ["ORDER-1024"]}}},
])
def test_pause_resume_and_order_denial_take_precedence_over_approved_refund(monkeypatch, denial):
    from unittest.mock import Mock

    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    tenant = {"organization_id": "demo-org"}
    action = refund_payload(agent="approval", amount="120.00")
    policy_url = "/api/v1/agents/agent-approval/policies"
    rules = {
        "allow_tools": ["issue_refund"], "deny_tools": [], "allow_orders": ["ORDER-1024"],
        "daily_limit": "500.00", "monthly_limit": "175.00", "approval_threshold": "100.00",
    }
    with client() as api:
        assert api.post(policy_url, params=tenant, headers=ADMIN, json={
            "version": "phase4-allowed", "rules": rules,
        }).status_code == 201
        pending = api.post("/api/v1/execute", json=action).json()
        assert pending["decision"] == "REQUIRE_APPROVAL"
        approval_id = pending["approval_id"]
        assert api.post(f"/api/v1/approvals/{approval_id}/approve", params=tenant, headers=REVIEWER).status_code == 200
        approved = {**action, "approval_id": approval_id}

        change_pause(api, "pause")
        assert api.post("/api/v1/execute", json=approved).json()["reason_codes"] == ["ORGANIZATION_PAUSED"]
        change_pause(api, "resume")
        assert api.post("/api/v1/execute", json=approved).json()["reason_codes"] == ["INVALID_APPROVAL"]
        assert api.post(policy_url, params=tenant, headers=ADMIN, json={
            "version": "phase4-denied", "rules": {**rules, **denial},
        }).status_code == 201
        for payload in (action, approved):
            assert api.post("/api/v1/execute", json=payload).json()["reason_codes"] == ["EXPLICIT_RESOURCE_DENY"]
        dispatch.assert_not_called()


@pytest.mark.parametrize(("daily_limit", "monthly_limit", "reason"), [
    ("175.00", "500.00", "DAILY_LIMIT_EXCEEDED"),
    ("500.00", "175.00", "MONTHLY_LIMIT_EXCEEDED"),
    ("175.00", "175.00", "DAILY_LIMIT_EXCEEDED"),
])
def test_budget_precedence_preserves_approved_action_and_exact_retries(monkeypatch, daily_limit, monthly_limit, reason):
    from datetime import datetime, timezone
    from unittest.mock import Mock

    from app.models import ApprovalRequest

    monkeypatch.setattr("app.gateway.utcnow", lambda: datetime(2030, 6, 1, 12, tzinfo=timezone.utc))
    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    tenant = {"organization_id": "demo-org"}
    action = refund_payload(agent="approval", amount="120.00", idempotency_key="approved")
    spend = refund_payload(agent="approval", amount="60.00", idempotency_key="spend")
    with client() as api:
        assert api.post("/api/v1/agents/agent-approval/policies", params=tenant, headers=ADMIN, json={
            "version": "phase4-budgets", "rules": {
                "allow_tools": ["issue_refund"], "deny_tools": [], "allow_orders": ["ORDER-1024"],
                "daily_limit": daily_limit, "monthly_limit": monthly_limit, "approval_threshold": "100.00",
            },
        }).status_code == 201
        pending = api.post("/api/v1/execute", json=action).json()
        assert pending["decision"] == "REQUIRE_APPROVAL"
        approval_id = pending["approval_id"]
        assert api.post(f"/api/v1/approvals/{approval_id}/approve", params=tenant, headers=REVIEWER).status_code == 200
        original = api.post("/api/v1/execute", json=spend).json()
        assert original["execution_status"] == "SUCCEEDED"
        assert api.post("/api/v1/execute", json=spend).json() == original
        # Another $56 would exceed the tightest cap if the stored retry were counted twice.
        remaining = refund_payload(agent="approval", amount="56.00", idempotency_key="remaining")
        assert api.post("/api/v1/execute", json=remaining).json()["execution_status"] == "SUCCEEDED"
        blocked = api.post("/api/v1/execute", json={**action, "approval_id": approval_id}).json()
        assert blocked == {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": [reason]}
        assert dispatch.call_count == 2
        with db.SessionLocal() as session:
            assert session.get(ApprovalRequest, approval_id).consumed_at is None
        assert api.get("/api/v1/audit/verify", params=tenant, headers=ADMIN).json()["valid"]


def test_pause_blocks_new_actions_but_preserves_exact_cached_retry(monkeypatch):
    from unittest.mock import Mock

    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    with client() as api:
        completed = refund_payload()
        original = api.post("/api/v1/execute", json=completed).json()
        assert original["execution_status"] == "SUCCEEDED"
        paused = change_pause(api, "pause")
        assert paused["execution_paused"] is True and paused["version"] == 2
        assert api.post("/api/v1/execute", json=completed).json() == original
        for conflict in (refund_payload(amount="75.00"), refund_payload(agent="approval")):
            assert api.post("/api/v1/execute", json=conflict).json()["reason_codes"] == ["IDEMPOTENCY_CONFLICT"]

        action = refund_payload(amount="75.00", idempotency_key="new-key")
        blocked = api.post("/api/v1/execute", json=action).json()
        assert blocked == {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["ORGANIZATION_PAUSED"]}
        credential = action.pop("credential")
        advisory = api.post("/api/v1/verify", json=action, headers={"Authorization": f"Bearer {credential}"}).json()
        assert advisory["decision"] == "BLOCK" and advisory["reason_codes"] == ["ORGANIZATION_PAUSED"]
        dispatch.assert_called_once()
        records = api.get("/api/v1/audit/records?organization_id=demo-org", headers=ADMIN).json()
        assert any(
            row["payload"]["event"] == "execution_blocked"
            and row["payload"]["reason_codes"] == ["ORGANIZATION_PAUSED"]
            for row in records
        )
        assert credential not in str(records)

        resumed = change_pause(api, "resume")
        assert resumed["execution_paused"] is False and resumed["version"] == 3
        restricted = refund_payload(agent="unauthorized", idempotency_key="restricted")
        assert api.post("/api/v1/execute", json=restricted).json()["decision"] == "BLOCK"
        action["credential"] = credential
        assert api.post("/api/v1/execute", json=action).json()["execution_status"] == "SUCCEEDED"
        assert dispatch.call_count == 2


def test_pause_survives_restart_and_no_op_preserves_metadata_and_audit():
    with client() as api:
        original = api.get(f"{DEMO_CONTROLS}/controls", headers=ADMIN).json()
        assert original["version"] == 1 and original["execution_paused"] is False
        assert change_pause(api, "resume") == original
        paused = change_pause(api, "pause", "  Synthetic incident  ")
        assert paused["reason"] == "Synthetic incident"
        assert change_pause(api, "pause", "Repeated request") == paused
    with client() as api:
        assert api.get(f"{DEMO_CONTROLS}/controls", headers=ADMIN).json() == paused
        assert api.post("/api/v1/execute", json=refund_payload()).json()["reason_codes"] == ["ORGANIZATION_PAUSED"]
        resumed = change_pause(api, "resume")
        assert change_pause(api, "resume", "Repeated request") == resumed
        records = api.get("/api/v1/audit/records?organization_id=demo-org", headers=ADMIN).json()
        transitions = [row["payload"] for row in records if row["payload"]["event"] == "organization_execution_control_changed"]
        assert [(row["previous_execution_paused"], row["execution_paused"], row["version"]) for row in transitions] == [
            (False, True, 2), (True, False, 3),
        ]
        assert transitions[0]["operator_id"] == "demo-admin"
        assert transitions[0]["organization_id"] == "demo-org"
        assert transitions[0]["reason"] == paused["reason"]
        assert transitions[0]["timestamp"]
        assert api.get("/api/v1/audit/verify?organization_id=demo-org", headers=ADMIN).json()["valid"]


@pytest.mark.parametrize("legacy", [False, True], ids=["before-pause", "before-feature"])
def test_approval_binding_rejects_stale_approvals(monkeypatch, legacy):
    from unittest.mock import Mock

    from app.gateway import Gateway
    from app.models import Agent, ApprovalRequest, Policy, RegisteredTool

    dispatch = Mock(wraps=main_module._environment.execute_refund)
    monkeypatch.setattr(main_module._environment, "execute_refund", dispatch)
    action = refund_payload(agent="approval", amount="150.00")
    tenant = {"organization_id": "demo-org"}
    with client() as api:
        approval_id = api.post("/api/v1/execute", json=action).json()["approval_id"]
        assert api.post(f"/api/v1/approvals/{approval_id}/approve", params=tenant, headers=REVIEWER).status_code == 200
        if legacy:
            with db.SessionLocal.begin() as session:
                approval = session.get(ApprovalRequest, approval_id)
                policy = session.query(Policy).filter_by(agent_id=approval.agent_id).one()
                agent = session.get(Agent, approval.agent_id)
                tool = session.query(RegisteredTool).filter_by(organization_id=approval.organization_id).one()
                approval.action_fingerprint = Gateway(session, main_module._environment)._fingerprint(
                    approval.organization_id, approval.agent_id, approval.session_id, approval.tool_name,
                    approval.action_parameters, [policy.version, policy.rules, agent.credential_hash, tool.version],
                )
        else:
            change_pause(api, "pause")
            paused = api.post("/api/v1/execute", json={**action, "approval_id": approval_id}).json()
            assert paused["reason_codes"] == ["ORGANIZATION_PAUSED"]
            change_pause(api, "resume")

        stale = api.post("/api/v1/execute", json={**action, "approval_id": approval_id}).json()
        assert stale["reason_codes"] == ["INVALID_APPROVAL"]
        dispatch.assert_not_called()
        new_id = api.post("/api/v1/execute", json=action).json()["approval_id"]
        assert new_id != approval_id
        assert api.post(f"/api/v1/approvals/{new_id}/approve", params=tenant, headers=REVIEWER).status_code == 200
        assert api.post("/api/v1/execute", json={**action, "approval_id": new_id}).json()["execution_status"] == "SUCCEEDED"
        dispatch.assert_called_once()


def test_control_routes_validate_input_and_reject_demo_agent_and_reviewer():
    agent = {"Authorization": "Bearer demo-permitted-key-123456"}
    with client() as api:
        for headers in (agent, REVIEWER, {}):
            assert api.get(f"{DEMO_CONTROLS}/controls", headers=headers).status_code == 401
            for operation in ("pause", "resume"):
                assert api.post(f"{DEMO_CONTROLS}/{operation}", headers=headers, json={"reason": "Test"}).status_code == 401
        for payload in ({}, {"reason": "  "}, {"reason": 123}, {"reason": "x" * 1001},
                        {"reason": "test\x00"}, {"reason": "Test", "paused": True}):
            assert api.post(f"{DEMO_CONTROLS}/pause", headers=ADMIN, json=payload).status_code == 422
        assert api.get(f"{DEMO_CONTROLS}/controls", headers=ADMIN).json()["version"] == 1


def test_deployment_pause_is_tenant_scoped_with_named_operator_attribution(monkeypatch):
    import json
    from datetime import timedelta
    from hashlib import sha256

    from app.models import Policy, RegisteredTool, utcnow

    identities = []
    headers = {}
    for identity, tenant, role, expired in (
        ("alpha-admin", "alpha", "ADMIN", False),
        ("beta-admin", "beta", "ADMIN", False),
        ("alpha-expired", "alpha", "ADMIN", True),
    ):
        token = f"synthetic-deployment-token-{identity}"
        headers[identity] = {"Authorization": f"Bearer {token}"}
        identities.append({
            "id": identity, "organization_id": tenant, "role": role,
            "token_sha256": sha256(token.encode()).hexdigest(),
            "expires_at": (utcnow() + timedelta(days=-1 if expired else 1)).isoformat(),
        })
    monkeypatch.setenv("VERITYGRID_OPERATOR_IDENTITIES", json.dumps(identities))
    with client() as api:
        for operation in ("pause", "resume"):
            for actor in ("beta-admin", "alpha-expired"):
                response = api.post(f"/api/v1/organizations/alpha/{operation}", headers=headers[actor], json={"reason": "Test"})
                assert response.status_code == 401
        paused = api.post("/api/v1/organizations/alpha/pause", headers=headers["alpha-admin"], json={"reason": "Test"})
        assert paused.status_code == 200 and paused.json()["operator_id"] == "alpha-admin"
        assert api.get("/api/v1/organizations/beta/controls", headers=headers["beta-admin"]).json()["execution_paused"] is False
        audit = api.get("/api/v1/audit/records?organization_id=alpha", headers=headers["alpha-admin"]).json()
        assert audit[0]["payload"]["operator_id"] == "alpha-admin"

        credential = "test-beta-agent-credential"
        registration = api.post("/api/v1/agents", headers=headers["beta-admin"], json={
            "organization_id": "beta", "name": "Synthetic beta agent", "credential": credential,
        })
        assert registration.status_code == 200
        agent_id = registration.json()["id"]
        with db.SessionLocal.begin() as session:
            session.add(RegisteredTool(organization_id="beta", name="issue_refund"))
            session.add(Policy(organization_id="beta", agent_id=agent_id, version="beta-v1", rules={
                "allow_tools": ["issue_refund"], "deny_tools": [], "daily_limit": "500.00",
                "approval_threshold": "100.00",
            }))
        result = api.post("/api/v1/execute", json=refund_payload(
            organization_id="beta", agent_id=agent_id, credential=credential,
        )).json()
        assert result["execution_status"] == "SUCCEEDED"


def test_emergency_control_change_rolls_back_if_audit_write_fails(monkeypatch):
    import app.management as management

    def fail_audit(*_args, **_kwargs):
        raise RuntimeError("Synthetic audit failure")

    with TestClient(main_module.app, raise_server_exceptions=False) as api:
        before = api.get(f"{DEMO_CONTROLS}/controls", headers=ADMIN).json()
        with monkeypatch.context() as patch:
            patch.setattr(management, "append_audit", fail_audit)
            response = api.post(f"{DEMO_CONTROLS}/pause", headers=ADMIN, json={"reason": "Test"})
        assert response.status_code == 500
        assert api.get(f"{DEMO_CONTROLS}/controls", headers=ADMIN).json() == before
        assert api.get("/api/v1/audit/records?organization_id=demo-org", headers=ADMIN).json() == []


@pytest.mark.parametrize("missing_table", [False, True], ids=["missing-row", "unreadable-table"])
def test_unavailable_emergency_controls_fail_closed_even_after_restart(gateway_database, monkeypatch, missing_table):
    from app.models import OrganizationControl

    monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Unavailable controls dispatched"))
    with client() as api:
        change_pause(api, "pause")
    with gateway_database.begin() as connection:
        if missing_table:
            OrganizationControl.__table__.drop(connection)
        else:
            connection.execute(OrganizationControl.__table__.delete())

    with client() as api:
        assert api.get(f"{DEMO_CONTROLS}/controls", headers=ADMIN).status_code == 503
        response = api.post(f"{DEMO_CONTROLS}/resume", headers=ADMIN, json={"reason": "Test"})
        assert response.status_code == 503
        blocked = api.post("/api/v1/execute", json=refund_payload()).json()
        assert blocked["decision"] == "BLOCK"
        assert blocked["reason_codes"] == ["ORGANIZATION_CONTROL_UNAVAILABLE"]
        audit = api.get("/api/v1/audit/records?organization_id=demo-org", headers=ADMIN).json()
        assert audit[-1]["payload"]["reason_codes"] == ["ORGANIZATION_CONTROL_UNAVAILABLE"]


def test_pause_and_execution_are_serialized(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    import app.management as management

    audit_started = Event()
    execution_attempted_lock = Event()
    release_pause = Event()
    append_audit = management.append_audit
    lock_writes = db.lock_writes

    def hold_pause_open(*args, **kwargs):
        audit_started.set()
        assert release_pause.wait(10)
        return append_audit(*args, **kwargs)

    def observe_lock_attempt(session):
        if audit_started.is_set():
            execution_attempted_lock.set()
        lock_writes(session)

    monkeypatch.setattr(management, "append_audit", hold_pause_open)
    monkeypatch.setattr(db, "lock_writes", observe_lock_attempt)
    monkeypatch.setattr(main_module._environment, "execute_refund", lambda *_: pytest.fail("Paused action dispatched"))
    with client() as api, ThreadPoolExecutor(max_workers=2) as pool:
        paused = pool.submit(change_pause, api, "pause")
        try:
            assert audit_started.wait(10)
            execution = pool.submit(api.post, "/api/v1/execute", json=refund_payload())
            assert execution_attempted_lock.wait(10)
            assert not execution.done()
        finally:
            release_pause.set()
        assert paused.result(timeout=10)["execution_paused"] is True
        assert execution.result(timeout=10).json()["reason_codes"] == ["ORGANIZATION_PAUSED"]


def test_additive_control_migration_backfills_existing_organizations(gateway_database):
    from app.models import Organization, OrganizationControl

    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    with gateway_database.begin() as connection:
        config.attributes["connection"] = connection
        if gateway_database.dialect.name == "postgresql":
            command.downgrade(config, "0001")
        else:
            command.upgrade(config, "0001")
        connection.execute(Organization.__table__.insert().values(id="legacy-org", name="Legacy organization"))
        command.upgrade(config, "head")
        command.check(config)
        control = connection.execute(OrganizationControl.__table__.select()).mappings().one()
        assert control["organization_id"] == "legacy-org"
        assert control["execution_paused"] is False and control["version"] == 1


@pytest.mark.skipif(bool(getenv("VERITYGRID_TEST_POSTGRES_URL")), reason="Legacy SQLite startup path")
def test_legacy_sqlite_startup_initializes_controls_without_replacing_existing_data(gateway_database):
    from app.models import Base, DownstreamRefund, ExecutionIntent, Organization, OrganizationControl

    tables = [
        table for table in Base.metadata.sorted_tables
        if table not in (OrganizationControl.__table__, ExecutionIntent.__table__, DownstreamRefund.__table__)
    ]
    with gateway_database.begin() as connection:
        Base.metadata.create_all(connection, tables=tables)
        connection.execute(Organization.__table__.insert().values(id="demo-org", name="Legacy name"))
    with client() as api:
        response = api.get(f"{DEMO_CONTROLS}/controls", headers=ADMIN)
        assert response.status_code == 200
        assert response.json()["version"] == 1 and response.json()["execution_paused"] is False
        with db.SessionLocal() as session:
            assert session.get(Organization, "demo-org").name == "Legacy name"


@pytest.mark.skipif(bool(getenv("VERITYGRID_TEST_POSTGRES_URL")), reason="Version 1 SQLite startup path")
def test_sqlite_upgrade_keeps_existing_execution_results_and_pause(gateway_database):
    from sqlalchemy import text

    from app.models import DownstreamRefund, ExecutionIntent

    with client() as api:
        completed = api.post("/api/v1/execute", json=refund_payload()).json()
        assert completed["execution_status"] == "SUCCEEDED"
        paused = change_pause(api, "pause")
    with gateway_database.begin() as connection:
        DownstreamRefund.__table__.drop(connection)
        ExecutionIntent.__table__.drop(connection)
        connection.execute(text("PRAGMA user_version = 1"))

    with client() as api:
        assert api.get(f"{DEMO_CONTROLS}/controls", headers=ADMIN).json() == paused
        assert api.post("/api/v1/execute", json=refund_payload()).json() == completed
        change_pause(api, "resume")
        new_action = refund_payload(amount="25.00", idempotency_key="after-upgrade")
        result = api.post("/api/v1/execute", json=new_action).json()
        assert result["execution_status"] == "SUCCEEDED"
        with db.SessionLocal() as observer:
            assert observer.get(ExecutionIntent, ("demo-org", "after-upgrade")).execution_id == result["execution_id"]


@pytest.mark.skipif(bool(getenv("VERITYGRID_TEST_POSTGRES_URL")), reason="Version 3 SQLite startup path")
def test_sqlite_upgrade_adds_stripe_event_inbox(gateway_database):
    from sqlalchemy import text
    from app.models import StripeTestEvent

    with client() as api:
        paused = change_pause(api, "pause")
    with gateway_database.begin() as connection:
        StripeTestEvent.__table__.drop(connection)
        connection.execute(text("PRAGMA user_version = 3"))
    with client() as api:
        assert api.get(f"{DEMO_CONTROLS}/controls", headers=ADMIN).json() == paused
        with db.SessionLocal() as session:
            assert session.scalar(text("PRAGMA user_version")) == 11
            assert session.query(StripeTestEvent).count() == 0


@pytest.mark.skipif(bool(getenv("VERITYGRID_TEST_POSTGRES_URL")), reason="Version 4 SQLite startup path")
def test_sqlite_upgrade_preserves_open_refund_monitor_items(gateway_database):
    from sqlalchemy import text

    from app.models import StripeTestEvent

    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    with gateway_database.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0005")
        connection.execute(text(
            "INSERT INTO stripe_test_events (event_id, event_type, charge_id, receipt_id, operation_id, "
            "amount_cents, received_at) VALUES ('evt_old', 'refund.failed', 'ch_demo', 're_demo', "
            "'operation', 1, CURRENT_TIMESTAMP)"
        ))
    with client(), db.SessionLocal() as session:
        old = session.get(StripeTestEvent, "evt_old")
        assert old.monitor_attempts == 0 and old.next_check_at is None and old.processed_at is None
        assert session.scalar(text("PRAGMA user_version")) == 11


@pytest.mark.parametrize("period", ["daily", "monthly"])
def test_shared_budget_serializes_different_agents(period):
    from concurrent.futures import ThreadPoolExecutor
    from decimal import Decimal

    url = "/api/v1/organizations/demo-org/budget"
    change = {"daily_limit": None, "monthly_limit": None, "reason": "Shared cap"}
    with client() as api:
        assert api.put(url, headers=REVIEWER, json=change).status_code == 401
        assert api.get(url, headers=REVIEWER).status_code == 401
        assert api.put(url, headers=ADMIN, json={**change, "daily_limit": "0.001"}).status_code == 422
        cap = {**change, f"{period}_limit": "75.00"}
        assert api.put(url, headers=ADMIN, json=cap).status_code == 200

        def execute(agent):
            payload = refund_payload(agent=agent, idempotency_key=agent)
            return api.post("/api/v1/execute", json=payload).json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(execute, ("permitted", "approval")))
        assert sorted(r["execution_status"] for r in results) == ["BLOCKED", "SUCCEEDED"]
        assert any(r.get("reason_codes") == [f"ORGANIZATION_{period.upper()}_LIMIT_EXCEEDED"] for r in results)
        exact = refund_payload(amount="25.00", idempotency_key="exact")
        assert api.post("/api/v1/execute", json=exact).json()["execution_status"] == "SUCCEEDED"
        snapshot = api.get(url, headers=ADMIN).json()[period]
        assert Decimal(snapshot["spent"]) == 75
        assert Decimal(snapshot["remaining"]) == 0
        assert api.put(url, headers=ADMIN, json=change).json()[period]["limit"] is None


def test_shared_budget_rejects_stale_dashboard_edits():
    url = "/api/v1/organizations/demo-org/budget"
    with client() as api:
        original = api.get(url.replace("/budget", "/overview"), headers=ADMIN).json()["budget"]
        change = {"daily_limit": "50.01", "monthly_limit": None, "reason": "First edit",
                  "expected_version": original["version"]}
        assert api.put(url, headers=REVIEWER, json=change).status_code == 401
        saved = api.put(url, headers=ADMIN, json=change).json()
        assert saved["version"] == original["version"] + 1
        stale = api.put(url, headers=ADMIN, json={**change, "daily_limit": None})
        assert stale.status_code == 409
        latest = api.get(url, headers=ADMIN).json()
        assert latest["daily"]["limit"] == "50.01"
        assert latest["version"] == saved["version"]
        cleared = api.put(url, headers=ADMIN, json={**change, "daily_limit": None,
                                                    "expected_version": latest["version"]})
        assert cleared.json()["daily"]["limit"] is None


def test_operator_overview_is_admin_only_and_tenant_scoped():
    from datetime import timedelta
    from app.models import VerificationDecision, ApprovalRequest, utcnow

    url = "/api/v1/organizations/demo-org/overview"
    with client() as api:
        for headers in ({}, REVIEWER):
            assert api.get(url, headers=headers).status_code == 401
        assert api.get(url.replace("demo-org", "other"), headers=ADMIN).status_code == 401
        assert api.get(url + "?days=365", headers=ADMIN).status_code == 422
        initial = api.get(url, headers=ADMIN)
        assert initial.status_code == 200
        assert initial.headers["cache-control"] == "no-store"
        assert len(initial.json()["activity"]) == 7
        assert initial.json()["active_agents"] == 3
        assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "SUCCEEDED"
        api.post("/api/v1/execute", json=refund_payload("approval", "120.00", idempotency_key="review"))
        with db.SessionLocal.begin() as session:
            for org, age in [("other", 0), ("demo-org", 7), ("demo-org", 6)]:
                session.add(VerificationDecision(
                    organization_id=org, agent_id="agent-permitted", session_id="private", tool_name="issue_refund",
                    action_parameters={}, decision="BLOCK", reason_codes=[], explanation="private",
                    policy_version="test", latency_ms=1, created_at=utcnow() - timedelta(days=age),
                ))
        response = api.get(url, headers=ADMIN)
        assert "private" not in response.text
        overview = response.json()
        assert overview["pending_approvals"] == 1
        assert overview["activity"][0]["blocked"] == 1
        assert sum(day["blocked"] for day in overview["activity"]) == 1
        assert overview["activity"][-1]["allowed"] == 1
        assert overview["activity"][-1]["review"] == 1
        assert float(overview["budget"]["daily"]["spent"]) == 50
        with db.SessionLocal.begin() as session:
            session.query(ApprovalRequest).one().expires_at = utcnow() - timedelta(seconds=1)
        longer = api.get(url + "?days=30", headers=ADMIN).json()
        assert longer["pending_approvals"] == 0
        assert len(longer["activity"]) == 30
        assert sum(day["blocked"] for day in longer["activity"]) == 2


def test_refund_holds_filter_by_agent_before_pagination_without_dispatch(monkeypatch, tmp_path):
    adapter = SimulatedDownstreamRefunds(tmp_path / "holds.db", defer=True)
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    url = "/api/v1/refund-holds"
    tenant = {"organization_id": "demo-org"}
    selected = {**tenant, "agent_id": "agent-permitted"}
    with client() as api:
        for agent, amount in (("approval", "5.00"), ("permitted", "10.00"), ("permitted", "15.00")):
            body = refund_payload(agent=agent, amount=amount, idempotency_key=f"hold-{amount}")
            assert api.post("/api/v1/execute", json=body).json()["execution_status"] == "PENDING"
        all_rows = api.get(url, headers=ADMIN, params=tenant).json()
        assert len(all_rows) == 3
        expected = [row for row in all_rows if row["agent_id"] == selected["agent_id"]]
        assert len(expected) == 2
        for offset in range(3):
            page = api.get(url, headers=ADMIN, params={**selected, "offset": offset, "limit": 1})
            assert page.json() == expected[offset:offset + 1]
        assert api.get(url, headers=ADMIN, params={**tenant, "agent_id": "missing"}).json() == []
        assert api.get(url, headers=ADMIN, params={**tenant, "agent_id": ""}).status_code == 422
        assert api.get(url, headers=REVIEWER, params=selected).status_code == 401
        assert api.get(url, headers=ADMIN, params={**selected, "organization_id": "other"}).status_code == 401
        assert len(adapter.submissions) == 3 and adapter.lookups == []


def test_shared_budget_counts_another_agents_hold(monkeypatch, tmp_path):
    from decimal import Decimal

    adapter = SimulatedDownstreamRefunds(tmp_path / "shared.db", defer=True)
    monkeypatch.setattr(main_module.app.state, "downstream_refunds", adapter, raising=False)
    with client() as api:
        assert api.post("/api/v1/execute", json=refund_payload()).json()["execution_status"] == "PENDING"
        url = "/api/v1/organizations/demo-org/budget"
        change = {"daily_limit": "60", "monthly_limit": None, "reason": "Count existing holds"}
        snapshot = api.put(url, headers=ADMIN, json=change).json()["daily"]
        assert Decimal(snapshot["reserved"]) == 50
        assert Decimal(snapshot["remaining"]) == 10
        other = refund_payload(agent="approval", amount="15.00", idempotency_key="other")
        assert api.post("/api/v1/execute", json=other).json()["reason_codes"] == ["ORGANIZATION_DAILY_LIMIT_EXCEEDED"]
        assert len(adapter.submissions) == 1


def test_corrupt_shared_limit_blocks_execution():
    from app.models import OrganizationControl

    with client() as api:
        with db.SessionLocal.begin() as session:
            session.get(OrganizationControl, "demo-org").daily_refund_limit = "Infinity"
        result = api.post("/api/v1/execute", json=refund_payload()).json()
        assert result["reason_codes"] == ["ORGANIZATION_CONTROL_UNAVAILABLE"]


@pytest.mark.skipif(bool(getenv("VERITYGRID_TEST_POSTGRES_URL")), reason="SQLite startup upgrade")
def test_shared_budget_upgrade_keeps_existing_pause(gateway_database):
    from sqlalchemy import text

    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    with gateway_database.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0006")
        connection.execute(text("INSERT INTO organizations (id, name, created_at) VALUES ('demo-org', 'demo', CURRENT_TIMESTAMP)"))
        connection.execute(text(
            "INSERT INTO organization_controls (organization_id, execution_paused, version, updated_at) "
            "VALUES ('demo-org', 1, 2, CURRENT_TIMESTAMP)"
        ))
    with client() as api:
        assert api.get(f"{DEMO_CONTROLS}/controls", headers=ADMIN).json()["execution_paused"]
        snapshot = api.get(f"{DEMO_CONTROLS}/budget", headers=ADMIN).json()
        assert snapshot["daily"]["limit"] is None and snapshot["monthly"]["limit"] is None


def test_human_identity_is_neither_operator_token_nor_agent_credential():
    from app.identities import bootstrap_admin

    with client() as api:
        with db.SessionLocal() as session:
            user_id = bootstrap_admin(session, organization_id="demo-org",
                                      issuer="https://issuer.example", subject="admin")
        path = "/api/v1/agents?organization_id=demo-org"
        assert api.get(path, headers={"Authorization": "Bearer " + user_id}).status_code == 401
        assert api.get(path, headers=ADMIN).status_code == 200
        request = {
            "organization_id": "demo-org", "agent_id": "agent-permitted", "session_id": "human-test",
            "tool_name": "issue_refund", "parameters": {"order_id": "ORDER-1024", "amount": "1.00"},
        }
        for token, expected in [(user_id, 401), ("demo-permitted-key-123456", 200)]:
            assert api.post("/api/v1/verify", headers={"Authorization": "Bearer " + token},
                            json=request).status_code == expected
