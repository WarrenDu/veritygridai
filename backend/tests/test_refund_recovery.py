from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import Mock

import pytest

from app import gateway as gateway_module
from app.downstream import DownstreamOutcome, DownstreamUnavailable, Idempotency, can_submit
from app.tool_registry import REFUND_V1
from app.gateway import Gateway
from app.models import DownstreamRefund, ExecutionIntent, OrganizationControl, utcnow


@pytest.fixture
def recovery(monkeypatch):
    session = Mock()
    session.scalar.return_value = DownstreamRefund(
        id="refund-operation", organization_id="org", idempotency_key="request",
        decision_id="refund-decision", reserved_at=utcnow(),
        agent_id="agent", adapter_id="refund-adapter", order_id="ORDER-1024", amount="50.00",
    )
    session.get.return_value = ExecutionIntent(
        organization_id="org", idempotency_key="request", agent_id="agent", action_hash="bound-action",
    )
    adapter = Mock(adapter_id="refund-adapter", contract=REFUND_V1,
                   idempotency=Idempotency.HOLD_LIFETIME, supports_recovery_replay=True)
    events = []

    @contextmanager
    def transaction(db):
        assert db is session
        yield
        events.append("commit")

    monkeypatch.setattr(gateway_module, "write_transaction", transaction)
    control = Mock(return_value=OrganizationControl(organization_id="org", execution_paused=False))
    audit = Mock(side_effect=lambda *args, **kwargs: events.append("audit"))
    monkeypatch.setattr(gateway_module, "read_organization_control", control)
    monkeypatch.setattr(gateway_module, "append_audit", audit)
    return Gateway(session, Mock(), downstream=adapter), adapter, control, audit, events


@pytest.mark.parametrize(("field", "value"), [
    ("idempotency", None), ("idempotency", "hold_lifetime"), ("supports_recovery_replay", 1),
    ("adapter_id", ""), ("adapter_id", "a" * 101), ("adapter_id", "https://invalid.example"),
    ("submit", None), ("lookup", None), ("contract", None),
])
def test_invalid_write_configuration_cannot_submit_or_replay(recovery, field, value):
    _, adapter, *_ = recovery
    setattr(adapter, field, value)
    assert not can_submit(adapter, REFUND_V1, replay=False)
    assert not can_submit(adapter, REFUND_V1, replay=True)


def test_bounded_adapter_permits_initial_submission_and_lookup_only(recovery):
    gateway, adapter, _, _, _ = recovery
    adapter.idempotency = Idempotency.BOUNDED
    assert not can_submit(adapter, REFUND_V1, replay=False)  # Conflicting replay opt-in.
    adapter.supports_recovery_replay = False
    assert can_submit(adapter, REFUND_V1, replay=False)
    result = gateway.recover_downstream_refund("org", "refund-operation", "replay", "admin", "Retry")
    assert result["reason_codes"] == ["DOWNSTREAM_REPLAY_UNAVAILABLE"]
    adapter.lookup.return_value = None
    gateway.recover_downstream_refund("org", "refund-operation", "reconcile", "admin", "Check")
    adapter.lookup.assert_called_once_with("refund-operation", "org")
    adapter.submit.assert_not_called()


def test_lookup_rejects_contract_drift_even_for_matching_account(recovery):
    gateway, adapter, _, _, _ = recovery
    adapter.contract = REFUND_V1.model_copy(update={"version": "2"})
    result = gateway.recover_downstream_refund("org", "refund-operation", "reconcile", "admin", "Check")
    assert result["execution_status"] == "PENDING"
    adapter.lookup.assert_not_called()
    adapter.submit.assert_not_called()


def test_recovery_replay_commits_audit_before_submitting_the_original_refund(recovery):
    gateway, adapter, _, audit, events = recovery

    def submit(*args):
        assert events == ["audit", "commit"]
        raise TimeoutError

    adapter.submit.side_effect = submit
    result = gateway.recover_downstream_refund("org", "refund-operation", "replay", "admin", "Retry dispatch")

    assert result["execution_status"] == "PENDING"
    adapter.submit.assert_called_once_with("refund-operation", "org", "ORDER-1024", Decimal("50.00"))
    audit.assert_called_once_with(gateway.db, "org", {
        "event": "downstream_refund_recovery_requested",
        "operation_id": "refund-operation",
        "action": "replay",
        "reason": "Retry dispatch",
    }, operator_id="admin")
    gateway.db.delete.assert_not_called()


@pytest.mark.parametrize("outcome", [
    None,
    {"status": "SUCCEEDED"},
    DownstreamOutcome("SUCCEEDED", "ORDER-1024", Decimal("sNaN")),
    DownstreamOutcome("SUCCEEDED", "ORDER-2000", Decimal("50.00")),
    DownstreamOutcome("FAILED", "ORDER-1024", Decimal("25.00")),
    DownstreamUnavailable(),
])
def test_recovery_keeps_hold_when_lookup_cannot_confirm_the_original_refund(recovery, outcome):
    gateway, adapter, control, _, _ = recovery
    control.return_value.execution_paused = True
    if isinstance(outcome, Exception):
        adapter.lookup.side_effect = outcome
    else:
        adapter.lookup.return_value = outcome

    result = gateway.recover_downstream_refund("org", "refund-operation", "reconcile", "admin", "Check timeout")

    assert result["execution_status"] == "PENDING"
    assert result["reason_codes"] == ["DOWNSTREAM_OUTCOME_UNKNOWN"]
    adapter.lookup.assert_called_once_with("refund-operation", "org")
    adapter.submit.assert_not_called()
    gateway.db.add.assert_not_called()
    gateway.db.delete.assert_not_called()


def test_recovery_replay_refuses_a_different_adapter_account(recovery):
    gateway, adapter, _, audit, _ = recovery
    adapter.adapter_id = "different-account"

    result = gateway.recover_downstream_refund("org", "refund-operation", "replay", "admin", "Retry dispatch")

    assert result["reason_codes"] == ["DOWNSTREAM_REPLAY_UNAVAILABLE"]
    adapter.submit.assert_not_called()
    adapter.lookup.assert_not_called()
    audit.assert_not_called()
