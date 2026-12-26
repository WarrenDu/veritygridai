import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

import bcrypt
from sqlalchemy import select
from sqlalchemy.orm import Session

from .audit import append_audit
from .controls import read_organization_control
from .credentials import Scope, grant_allows
from .db import write_transaction
from .downstream import DownstreamAttempt, DownstreamOutcome, DownstreamUnavailable, Operation, RefundAdapter, can_submit
from .environment import OrderStatus, SyntheticOrderStatus, SyntheticRefundEnvironment
from .models import (
    Agent,
    ApprovalRequest,
    CredentialGrant,
    DownstreamRefund,
    ExecutionIntent,
    ExecutionRecord,
    Policy,
    VerificationDecision,
    utcnow,
)
from .policies import PolicyEngine, active_refund_policies
from .refund_spending import RefundSpending, recorded_refund
from .tool_registry import ORDER_STATUS_V1, REFUND_V1, Adapter, ToolContract, resolve_tool


@dataclass(frozen=True)
class PolicyEvaluation:
    decision: str
    reason_codes: list[str]
    explanation: str
    policy_version: str = "none"
    contract: ToolContract | None = None
    approval_fingerprint: str | None = None


class Gateway:
    def __init__(
        self, db: Session, environment: SyntheticRefundEnvironment,
        *, check_rate_limit: Callable[[str, str, Scope], None] | None = None,
        downstream: RefundAdapter | None = None,
        order_status: SyntheticOrderStatus | None = None,
    ) -> None:
        self.db = db
        self.environment = environment
        self.policy_engine = PolicyEngine()
        self.check_rate_limit = check_rate_limit
        self.downstream = downstream
        self.order_status = order_status

    def _eligible_agent(self, organization_id: str, agent_id: str, scope: Scope) -> Agent | None:
        agent = (
            self.db.query(Agent)
            .filter(
                Agent.id == agent_id,
                Agent.organization_id == organization_id,
                Agent.active.is_(True),
                Agent.disabled_at.is_(None),
            )
            .first()
        )
        if agent is None:
            return None
        grant = self.db.get(CredentialGrant, agent.id)
        if grant is not None and not grant_allows(grant, scope, utcnow()):
            return None
        return agent

    def authenticate(self, organization_id: str, agent_id: str, credential: str, scope: Scope) -> Agent | None:
        agent = self._eligible_agent(organization_id, agent_id, scope)
        if agent is None:
            return None
        try:
            valid = bcrypt.checkpw(credential.encode("utf-8"), agent.credential_hash.encode("utf-8"))
        except ValueError:
            return None
        if not valid:
            return None
        if self.check_rate_limit is not None:
            # Dry runs and advisory checks share the existing verification quota.
            self.check_rate_limit(agent.organization_id, agent.id, "verify" if scope == "simulate" else scope)
        return agent

    def verify(
        self, organization_id: str, agent_id: str, session_id: str, tool_name: str, parameters: dict,
        *, create_approval: bool = False,
    ) -> dict:
        decision, _, _ = self._verify(
            organization_id, agent_id, session_id, tool_name, parameters, create_approval=create_approval,
        )
        return decision

    def _evaluate(
        self, organization_id: str, agent_id: str, session_id: str, tool_name: str, parameters: dict,
    ) -> PolicyEvaluation:
        agent = self.db.query(Agent).filter(
            Agent.id == agent_id,
            Agent.organization_id == organization_id,
            Agent.active.is_(True),
            Agent.disabled_at.is_(None),
        ).first()
        if agent is None:
            return PolicyEvaluation("BLOCK", ["INVALID_OR_INACTIVE_AGENT"], "The agent identity is unknown or inactive.")

        control = read_organization_control(self.db, organization_id)
        if control is None:
            return PolicyEvaluation("BLOCK", ["ORGANIZATION_CONTROL_UNAVAILABLE"], "Organization execution controls are unavailable.")
        if control.execution_paused:
            return PolicyEvaluation("BLOCK", ["ORGANIZATION_PAUSED"], "The organization has paused protected execution.")

        tool = resolve_tool(self.db, organization_id, tool_name)
        if tool is None:
            return PolicyEvaluation("BLOCK", ["UNREGISTERED_TOOL"], "The tool is not registered or enabled.")

        policies = active_refund_policies(self.db, organization_id, agent_id)
        if len(policies) != 1:
            return PolicyEvaluation("BLOCK", ["POLICY_NOT_FOUND"], "Exactly one recognized policy must apply.")

        policy = policies[0]
        result = self.policy_engine.evaluate(policy, agent_id, tool_name, parameters, version=tool.version)
        fingerprint = None
        if result["decision"] == "REQUIRE_APPROVAL":
            fingerprint = self._fingerprint(
                organization_id, agent_id, session_id, tool_name, parameters,
                [policy.version, policy.rules, agent.credential_hash, tool.version, control.version],
            )
        return PolicyEvaluation(**result, policy_version=policy.version, contract=tool, approval_fingerprint=fingerprint)

    def simulate(
        self, organization_id: str, agent_id: str, session_id: str, tool_name: str, parameters: dict,
    ) -> dict:
        result = self._evaluate(organization_id, agent_id, session_id, tool_name, parameters)
        return {
            "mode": "SIMULATION",
            "decision": result.decision,
            "reason_codes": result.reason_codes,
            "explanation": result.explanation,
            "policy_version": result.policy_version,
            "tool_version": result.contract.version if result.contract else None,
            "side_effect": result.contract.side_effect.value if result.contract else None,
        }

    def _verify(
        self, organization_id: str, agent_id: str, session_id: str, tool_name: str, parameters: dict,
        *, create_approval: bool = False, for_execution: bool = False,
    ) -> tuple[dict, str | None, ToolContract | None]:
        started = time.perf_counter()
        result = self._evaluate(organization_id, agent_id, session_id, tool_name, parameters)
        tool = result.contract
        # Read review is handled only by the key-bound execution path below.
        if (for_execution or create_approval) and result.decision != "BLOCK" and tool is not REFUND_V1:
            if (tool is not ORDER_STATUS_V1 or tool.adapter is not Adapter.ORDER_STATUS
                    or type(self.order_status) is not SyntheticOrderStatus):
                result = PolicyEvaluation("BLOCK", ["UNSUPPORTED_TOOL"], "No execution adapter is available.",
                                          result.policy_version, tool)
            elif create_approval and result.decision == "REQUIRE_APPROVAL":
                result = PolicyEvaluation("BLOCK", ["READ_APPROVAL_UNAVAILABLE"], "Read approvals are unavailable.",
                                          result.policy_version, tool)
        decision = self._record_decision(
            started, organization_id, agent_id, session_id, tool_name, parameters,
            result.decision, result.reason_codes, result.explanation, result.policy_version, contract=tool,
        )
        if result.decision != "REQUIRE_APPROVAL":
            return decision, None, tool if result.decision == "ALLOW" else None

        fingerprint = result.approval_fingerprint
        assert tool is not None and fingerprint is not None
        if create_approval:
            decision["approval_id"] = self._open_approval(
                organization_id, agent_id, session_id, tool, parameters, fingerprint, decision,
            ).id
        return decision, fingerprint, tool

    def _open_approval(
        self, organization_id: str, agent_id: str, session_id: str, tool: ToolContract,
        parameters: dict, fingerprint: str, decision: dict,
    ) -> ApprovalRequest:
        approval = ApprovalRequest(
            organization_id=organization_id,
            agent_id=agent_id,
            session_id=session_id,
            tool_name=tool.name,
            tool_version=tool.version,
            side_effect=tool.side_effect.value,
            approval_reason=decision["reason_codes"][0],
            action_parameters=parameters,
            action_fingerprint=fingerprint,
            policy_version=decision["policy_version"],
            status="PENDING",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        self.db.add(approval)
        self.db.flush()
        append_audit(self.db, organization_id, {
            "event": "approval_requested",
            "approval_id": approval.id,
            "decision_id": decision["decision_id"],
            "tool_name": tool.name, "tool_version": tool.version, "side_effect": tool.side_effect.value,
            "approval_reason": approval.approval_reason, "policy_version": decision["policy_version"],
        })
        return approval

    def _approved_action(
        self, organization_id: str, agent_id: str, session_id: str, contract: ToolContract,
        parameters: dict, approval_id: str, expected_approval: str, decision: dict,
    ) -> ApprovalRequest | None:
        approval = self.db.query(ApprovalRequest).filter(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.organization_id == organization_id,
            ApprovalRequest.status == "APPROVED",
        ).first()
        expires = approval.expires_at if approval else None
        # Only refunds have legacy approvals predating contract metadata.
        metadata = (approval.tool_version, approval.side_effect, approval.approval_reason) if approval else None
        if (
            approval is None
            or approval.action_fingerprint != expected_approval
            or approval.agent_id != agent_id or approval.session_id != session_id
            or approval.tool_name != contract.name or approval.action_parameters != parameters
            or approval.policy_version != decision["policy_version"]
            or (metadata != (contract.version, contract.side_effect.value, decision["reason_codes"][0])
                and not (contract is REFUND_V1 and metadata == (None, None, None)))
            or approval.consumed_at is not None
            or expires is None
            or expires.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc)
        ):
            return None
        return approval

    def execute(
        self,
        organization_id: str,
        agent_id: str,
        session_id: str,
        credential: str,
        tool_name: str,
        parameters: dict,
        idempotency_key: str,
        approval_id: str | None = None,
        *, request_read_approval: bool = False,
    ) -> dict:
        # Pin the read contract without changing existing refund fingerprints.
        binding = [ORDER_STATUS_V1.version] if tool_name == ORDER_STATUS_V1.name else None
        action_hash = self._fingerprint(organization_id, agent_id, session_id, tool_name, parameters, binding)
        key = (organization_id, idempotency_key)
        with write_transaction(self.db):
            agent = self.authenticate(organization_id, agent_id, credential, "execute")
            if agent is None:
                return self._execution_blocked("INVALID_CREDENTIAL")
            if tool_name == ORDER_STATUS_V1.name:
                # Reauthorize before any cache access. The in-memory read and its
                # evidence commit under the same lock, without a refund reservation.
                return self._execute_order_status(
                    organization_id, agent_id, session_id, parameters, idempotency_key, action_hash, approval_id,
                    request_read_approval,
                )
            credential_hash = agent.credential_hash
            cached = self._cached_execution(organization_id, idempotency_key, agent_id, action_hash)
            if cached is not None:
                return cached
            intent = self.db.get(ExecutionIntent, key)
            if intent is None:
                self.db.add(ExecutionIntent(
                    organization_id=organization_id, idempotency_key=idempotency_key,
                    agent_id=agent_id, action_hash=action_hash,
                ))
            elif intent.agent_id != agent_id or intent.action_hash != action_hash:
                return self._execution_blocked("IDEMPOTENCY_CONFLICT")

        # The intent is committed before deciding whether to dispatch. Recheck
        # authorization under the new write lock without charging another rate-limit slot.
        self.db.expire_all()
        with write_transaction(self.db):
            agent = self._eligible_agent(organization_id, agent_id, "execute")
            if agent is None or agent.credential_hash != credential_hash:
                return self._execution_blocked("INVALID_CREDENTIAL")
            cached = self._cached_execution(organization_id, idempotency_key, agent_id, action_hash)
            if cached is not None:
                return cached
            intent = self.db.get(ExecutionIntent, key)
            if intent is None or intent.execution_id is not None:
                return self._execution_blocked("EXECUTION_INTENT_UNAVAILABLE")
            if intent.agent_id != agent_id or intent.action_hash != action_hash:
                return self._execution_blocked("IDEMPOTENCY_CONFLICT")
            pending = self.db.scalar(select(DownstreamRefund).filter_by(
                organization_id=organization_id, idempotency_key=idempotency_key,
            ))
            result = self._downstream_attempt(intent, pending, operation="lookup") if pending else self._execute_intent(
                intent, session_id, tool_name, parameters, approval_id,
            )
            if isinstance(result, dict):
                if "execution_id" not in result:
                    self.db.delete(intent)
                return result

        return self._resolve_downstream(result)

    def _execute_order_status(
        self, organization_id: str, agent_id: str, session_id: str, parameters: dict,
        key: str, action_hash: str, approval_id: str | None, request_read_approval: bool,
    ) -> dict:
        decision, fingerprint, contract = self._verify(
            organization_id, agent_id, session_id, ORDER_STATUS_V1.name, parameters, for_execution=True,
        )
        decision_id = decision["decision_id"]

        def block(reason: str) -> dict:
            append_audit(self.db, organization_id, {
                "event": "execution_blocked", "decision_id": decision_id, "reason": reason,
            })
            return self._execution_blocked(reason)

        if decision["decision"] not in ("ALLOW", "REQUIRE_APPROVAL"):
            return block(decision["reason_codes"][0])
        if contract is not ORDER_STATUS_V1 or self.order_status is None:
            return block("UNSUPPORTED_TOOL")
        if decision["decision"] == "REQUIRE_APPROVAL":
            if not request_read_approval and approval_id is None:
                return block("READ_APPROVAL_UNAVAILABLE")
            assert fingerprint is not None
            bound = self._fingerprint(organization_id, agent_id, session_id, contract.name, parameters,
                                      [fingerprint, key])
            approval = None
            if approval_id is not None:
                approval = self._approved_action(organization_id, agent_id, session_id, contract, parameters,
                                                 approval_id, bound, decision)
                if approval is None:
                    return block("INVALID_APPROVAL")
            # A completed key cannot authorize another disclosure under review.
            intent = self.db.get(ExecutionIntent, (organization_id, key))
            if intent is not None or self.db.scalar(select(ExecutionRecord.id).filter_by(
                organization_id=organization_id, idempotency_key=key,
            )) is not None:
                return block("IDEMPOTENCY_CONFLICT")
            if approval is None:
                review = self.db.scalar(select(ApprovalRequest).filter_by(
                    organization_id=organization_id, agent_id=agent_id, tool_name=contract.name,
                    action_fingerprint=bound,
                ))
                if review is None:
                    review = self._open_approval(organization_id, agent_id, session_id, contract, parameters,
                                                 bound, decision)
                elif (review.status not in ("PENDING", "APPROVED") or review.consumed_at is not None
                      or review.expires_at.replace(tzinfo=timezone.utc) <= utcnow()):
                    return block("INVALID_APPROVAL")
                return {"execution_status": "BLOCKED", "decision": "REQUIRE_APPROVAL", "approval_id": review.id}
            approval.consumed_at = utcnow()
            append_audit(self.db, organization_id, {
                "event": "approval_consumed", "approval_id": approval.id, "decision_id": decision_id,
            })
            existing = None
        else:
            if approval_id is not None:
                return block("INVALID_APPROVAL")
            if request_read_approval:
                return block("READ_APPROVAL_NOT_REQUIRED")
            intent = self.db.get(ExecutionIntent, (organization_id, key))
            if intent is not None and (intent.agent_id != agent_id or intent.action_hash != action_hash):
                return block("IDEMPOTENCY_CONFLICT")
            existing = self.db.scalar(select(ExecutionRecord).filter_by(organization_id=organization_id, idempotency_key=key))
        if existing is not None or intent is not None:
            if (existing is None or intent is None or existing.id != intent.execution_id
                    or existing.tool_name != contract.name or existing.agent_id != agent_id
                    or existing.result.get("action_hash") != action_hash):
                return block("IDEMPOTENCY_CONFLICT")

        status = self.order_status.lookup(organization_id, parameters["order_id"])
        if not isinstance(status, OrderStatus):
            return block("ORDER_UNAVAILABLE")
        result = {"status": "SUCCEEDED", "order_status": status.value}
        if existing is not None:
            # Never return a stored payload directly, even on an exact retry.
            if existing.status != "SUCCEEDED" or existing.result.get("tool_result") != result:
                return block("IDEMPOTENCY_CONFLICT")
            append_audit(self.db, organization_id, {
                "event": "order_status_retried", "decision_id": decision_id, "execution_id": existing.id,
            })
            return {"execution_status": "SUCCEEDED", "decision": "ALLOW",
                    "execution_id": existing.id, "execution": result}

        intent = ExecutionIntent(organization_id=organization_id, agent_id=agent_id,
                                 idempotency_key=key, action_hash=action_hash)
        self.db.add(intent)
        return self._record_execution(intent, contract.name, result, utcnow(), decision_id)

    def recover_downstream_refund(
        self, organization_id: str, operation_id: str, action: Literal["reconcile", "replay"],
        operator_id: str, reason: str,
    ) -> dict | None:
        with write_transaction(self.db):
            reservation = self.db.scalar(select(DownstreamRefund).filter_by(
                organization_id=organization_id, id=operation_id,
            ))
            if reservation is None:
                return None
            intent = self.db.get(ExecutionIntent, (organization_id, reservation.idempotency_key))
            if intent is None or intent.execution_id is not None or intent.agent_id != reservation.agent_id:
                return self._execution_blocked("EXECUTION_INTENT_UNAVAILABLE")
            if action == "replay":
                control = read_organization_control(self.db, organization_id)
                if control is None:
                    return self._execution_blocked("ORGANIZATION_CONTROL_UNAVAILABLE")
                if control.execution_paused:
                    return self._execution_blocked("ORGANIZATION_PAUSED")
                if (
                    self.downstream is None
                    or not can_submit(self.downstream, REFUND_V1, replay=True)
                    or self.downstream.adapter_id != reservation.adapter_id
                ):
                    return self._execution_blocked("DOWNSTREAM_REPLAY_UNAVAILABLE")
            attempt = self._downstream_attempt(intent, reservation, operation="replay" if action == "replay" else "lookup")
            append_audit(self.db, organization_id, {
                "event": "downstream_refund_recovery_requested",
                "operation_id": operation_id,
                "action": action,
                "reason": reason,
            }, operator_id=operator_id)

        return self._resolve_downstream(attempt, operator_id=operator_id)

    def reconcile_posted_refund(
        self, organization_id: str, execution_id: str, operator_id: str, reason: str,
    ) -> dict | None:
        """Check a posted refund without ever submitting or reviving a failed execution."""
        query = select(ExecutionRecord).filter_by(
            id=execution_id, organization_id=organization_id, tool_name="issue_refund",
        )
        already_failed = {
            "execution_id": execution_id, "execution_status": "FAILED", "reconciliation_status": "ALREADY_FAILED",
        }
        with self.db.begin():
            record = self.db.scalar(query)
            if record is None or not record.result.get("receipt"):
                return None
            if record.status == "FAILED":
                return already_failed
            receipt = record.result["receipt"]
            original = record.result["tool_result"]
            lookup = getattr(self.downstream, "lookup_receipt", None)
            if (self.downstream is None or not callable(lookup)
                    or getattr(self.downstream, "contract", None) is not REFUND_V1
                    or getattr(self.downstream, "adapter_id", None) != receipt["adapter_id"]
                    or record.status != "SUCCEEDED" or original["status"] != "SUCCEEDED"):
                return self._execution_blocked("RECEIPT_LOOKUP_UNAVAILABLE")

        # Network I/O must not hold the ledger lock. Re-read the binding under
        # the write lock so a stale success cannot undo another worker's failure.
        try:
            outcome = lookup(receipt["operation_id"], organization_id, receipt["receipt_id"])
        except (DownstreamUnavailable, TimeoutError):
            outcome = None
        self.db.expire_all()
        with write_transaction(self.db):
            record = self.db.scalar(query)
            if record is None or record.result.get("receipt") != receipt:
                return self._execution_blocked("RECEIPT_BINDING_CHANGED")
            if record.status == "FAILED":
                return already_failed
            if record.status != "SUCCEEDED" or record.result.get("tool_result") != original:
                return self._execution_blocked("RECEIPT_BINDING_CHANGED")
            status = "UNCONFIRMED"
            if (isinstance(outcome, DownstreamOutcome) and outcome.receipt_id == receipt["receipt_id"]
                    and isinstance(outcome.amount, Decimal) and outcome.amount.is_finite()
                    and outcome.order_id == original["order_id"] and outcome.amount == Decimal(original["amount"])):
                if outcome.status == "SUCCEEDED":
                    status = "CONFIRMED"
                elif outcome.status == "FAILED":
                    status = "CORRECTED"
                    failed = {**original, "status": "FAILED", "reason": outcome.reason or "DOWNSTREAM_FAILED"}
                    record.result = {**record.result, "original_tool_result": original, "tool_result": failed}
                    record.status = "FAILED"
            append_audit(self.db, organization_id, {
                "event": "refund_receipt_checked", "execution_id": execution_id, **receipt,
                "reason": reason, "reconciliation_status": status, "execution_status": record.status,
                "order_id": original["order_id"], "amount": original["amount"],
            }, operator_id=operator_id)
            return {"execution_id": execution_id, "execution_status": record.status, "reconciliation_status": status}

    @staticmethod
    def _execution_blocked(reason: str) -> dict:
        return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": [reason]}

    def _cached_execution(self, organization_id: str, idempotency_key: str, agent_id: str, action_hash: str) -> dict | None:
        existing = (
            self.db.query(ExecutionRecord)
            .filter(
                ExecutionRecord.organization_id == organization_id,
                ExecutionRecord.idempotency_key == idempotency_key,
            )
            .first()
        )
        if existing:
            if existing.agent_id != agent_id or existing.result.get("action_hash") != action_hash:
                return self._execution_blocked("IDEMPOTENCY_CONFLICT")
            return {
                "execution_status": existing.status, "decision": "ALLOW",
                "execution_id": existing.id, "execution": existing.result["tool_result"],
            }
        return None

    def _execute_intent(
        self, intent: ExecutionIntent, session_id: str, tool_name: str, parameters: dict, approval_id: str | None,
    ) -> dict | DownstreamAttempt:
        organization_id = intent.organization_id
        agent_id = intent.agent_id
        decision, expected_approval, contract = self._verify(
            organization_id, agent_id, session_id, tool_name, parameters,
            create_approval=approval_id is None, for_execution=True,
        )
        if approval_id is not None and decision["decision"] == "ALLOW":
            append_audit(self.db, organization_id, {
                "event": "execution_blocked", "reason": "INVALID_APPROVAL", "decision_id": decision["decision_id"],
            })
            return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["INVALID_APPROVAL"]}
        if decision["decision"] == "REQUIRE_APPROVAL":
            if not approval_id:
                append_audit(self.db, organization_id, {
                    "event": "execution_blocked", "reason": "APPROVAL_REQUIRED", "decision_id": decision["decision_id"],
                })
                return {"execution_status": "BLOCKED", "decision": "REQUIRE_APPROVAL", "approval_id": decision["approval_id"]}

            assert contract is not None and expected_approval is not None
            approval = self._approved_action(organization_id, agent_id, session_id, contract, parameters,
                                             approval_id, expected_approval, decision)
            if approval is None:
                append_audit(self.db, organization_id, {
                    "event": "execution_blocked", "reason": "INVALID_APPROVAL", "decision_id": decision["decision_id"],
                })
                return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["INVALID_APPROVAL"]}

        if decision["decision"] != "ALLOW" and decision["decision"] != "REQUIRE_APPROVAL":
            append_audit(self.db, organization_id, {
                "event": "execution_blocked", "decision_id": decision["decision_id"],
                "reason_codes": decision["reason_codes"],
            })
            return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": decision["reason_codes"]}

        if contract is REFUND_V1 and contract.adapter is Adapter.REFUND and tool_name == contract.name:
            if self.downstream is not None and not can_submit(self.downstream, contract, replay=False):
                append_audit(self.db, organization_id, {
                    "event": "execution_blocked", "reason": "INVALID_ADAPTER_BINDING",
                    "decision_id": decision["decision_id"],
                })
                return self._execution_blocked("INVALID_ADAPTER_BINDING")
            amount = str(parameters.get("amount", ""))
            refund_amount = Decimal(amount)
            policy = self.db.query(Policy).filter_by(
                organization_id=organization_id, version=decision["policy_version"]
            ).one()
            prior = self.db.query(ExecutionRecord).filter_by(
                organization_id=organization_id, tool_name=tool_name, status="SUCCEEDED"
            ).all()
            executed_at = utcnow()
            spending = RefundSpending(executed_at)
            shared = RefundSpending(executed_at)
            control = read_organization_control(self.db, organization_id)
            monthly_limit = policy.rules.get("monthly_limit")
            order_id = parameters["order_id"]
            order_total = Decimal(0)
            duplicate = False
            for execution in prior:
                refund = recorded_refund(execution)
                previous_amount = Decimal(refund["amount"])
                if refund["order_id"] == order_id:
                    order_total += previous_amount
                    duplicate |= previous_amount == refund_amount
                shared.add(previous_amount, execution.created_at)
                if execution.agent_id == agent_id:
                    spending.add(previous_amount, execution.created_at)
            reservations = self.db.scalars(select(DownstreamRefund).filter_by(organization_id=organization_id))
            for reservation in reservations:
                reserved_amount = Decimal(reservation.amount)
                if reservation.order_id == order_id:
                    order_total += reserved_amount
                    duplicate |= reserved_amount == refund_amount
                shared.add(reserved_amount, reservation.reserved_at)
                if reservation.agent_id == agent_id:
                    spending.add(reserved_amount, reservation.reserved_at)
            budget_block = None
            if spending.daily + refund_amount > Decimal(policy.rules["daily_limit"]):
                budget_block = "DAILY_LIMIT_EXCEEDED"
            elif monthly_limit is not None and spending.monthly + refund_amount > Decimal(monthly_limit):
                budget_block = "MONTHLY_LIMIT_EXCEEDED"
            elif control is None:
                budget_block = "ORGANIZATION_CONTROL_UNAVAILABLE"
            elif (control.daily_refund_limit is not None
                  and shared.daily + refund_amount > Decimal(control.daily_refund_limit)):
                budget_block = "ORGANIZATION_DAILY_LIMIT_EXCEEDED"
            elif (control.monthly_refund_limit is not None
                  and shared.monthly + refund_amount > Decimal(control.monthly_refund_limit)):
                budget_block = "ORGANIZATION_MONTHLY_LIMIT_EXCEEDED"
            if budget_block is not None:
                append_audit(self.db, organization_id, {
                    "event": "execution_blocked", "reason": budget_block,
                    "decision_id": decision["decision_id"],
                })
                return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": [budget_block]}
            if decision["decision"] == "REQUIRE_APPROVAL":
                approval.consumed_at = utcnow()
                append_audit(self.db, organization_id, {
                    "event": "approval_consumed", "approval_id": approval.id,
                    "decision_id": decision["decision_id"],
                })
            if duplicate:
                result = {"status": "FAILED", "reason": "DUPLICATE_REFUND"}
            else:
                result = self.environment.execute_refund(order_id, amount, order_total)
                if self.downstream is not None and result["status"] == "SUCCEEDED":
                    reservation = DownstreamRefund(
                        organization_id=organization_id, idempotency_key=intent.idempotency_key, agent_id=agent_id,
                        adapter_id=self.downstream.adapter_id, order_id=order_id, amount=amount,
                        decision_id=decision["decision_id"], reserved_at=executed_at,
                    )
                    self.db.add(reservation)
                    self.db.flush()
                    append_audit(self.db, organization_id, {
                        "event": "downstream_refund_reserved", "operation_id": reservation.id,
                        "decision_id": decision["decision_id"],
                    })
                    return self._downstream_attempt(intent, reservation, operation="submit")
        else:
            return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["UNSUPPORTED_TOOL"]}

        return self._record_execution(intent, tool_name, result, executed_at, decision["decision_id"])

    @staticmethod
    def _downstream_attempt(
        intent: ExecutionIntent, reservation: DownstreamRefund, *, operation: Operation,
    ) -> DownstreamAttempt:
        # SQLite drops the UTC offset when the hold is read back after adapter I/O.
        reserved_at = reservation.reserved_at
        if reserved_at.tzinfo is None:
            reserved_at = reserved_at.replace(tzinfo=timezone.utc)
        return DownstreamAttempt(
            decision_id=reservation.decision_id, reserved_at=reserved_at,
            operation_id=reservation.id, organization_id=intent.organization_id, idempotency_key=intent.idempotency_key,
            agent_id=intent.agent_id, action_hash=intent.action_hash, adapter_id=reservation.adapter_id,
            order_id=reservation.order_id, amount=Decimal(reservation.amount), operation=operation,
        )

    def _resolve_downstream(self, attempt: DownstreamAttempt, *, operator_id: str | None = None) -> dict:
        pending = {
            "execution_status": "PENDING", "decision": "ALLOW", "reason_codes": ["DOWNSTREAM_OUTCOME_UNKNOWN"],
        }
        if (self.downstream is None or getattr(self.downstream, "contract", None) is not REFUND_V1
                or getattr(self.downstream, "adapter_id", None) != attempt.adapter_id):
            return pending
        try:
            if attempt.operation in ("submit", "replay"):
                if not can_submit(self.downstream, REFUND_V1, replay=attempt.operation == "replay"):
                    return pending
                outcome = self.downstream.submit(
                    attempt.operation_id, attempt.organization_id, attempt.order_id, attempt.amount,
                )
            elif attempt.operation == "lookup":
                if not callable(getattr(self.downstream, "lookup", None)):
                    return pending
                outcome = self.downstream.lookup(attempt.operation_id, attempt.organization_id)
            else:
                return pending
        except (DownstreamUnavailable, TimeoutError):
            return pending
        if not self._matches_downstream_outcome(attempt, outcome):
            return pending

        self.db.expire_all()
        with write_transaction(self.db):
            cached = self._cached_execution(
                attempt.organization_id, attempt.idempotency_key, attempt.agent_id, attempt.action_hash,
            )
            if cached is not None:
                return cached
            reservation = self.db.get(DownstreamRefund, attempt.operation_id)
            intent = self.db.get(ExecutionIntent, (attempt.organization_id, attempt.idempotency_key))
            if reservation is None or intent is None or intent.execution_id is not None:
                return self._execution_blocked("EXECUTION_INTENT_UNAVAILABLE")
            # The provider call ran outside the write lock. Only settle the original binding.
            if (reservation.organization_id != attempt.organization_id
                    or reservation.idempotency_key != attempt.idempotency_key
                    or reservation.agent_id != attempt.agent_id
                    or self._downstream_attempt(intent, reservation, operation=attempt.operation) != attempt):
                return pending
            result = {"status": outcome.status, "order_id": reservation.order_id, "amount": reservation.amount}
            if outcome.status == "FAILED":
                result["reason"] = outcome.reason or "DOWNSTREAM_FAILED"
            posted = self._record_execution(
                intent, "issue_refund", result, reservation.reserved_at, reservation.decision_id,
                operation_id=reservation.id, operator_id=operator_id,
                receipt={
                    "operation_id": reservation.id, "adapter_id": reservation.adapter_id,
                    "receipt_id": outcome.receipt_id,
                } if outcome.receipt_id else None,
            )
            self.db.delete(reservation)
            return posted

    @staticmethod
    def _matches_downstream_outcome(attempt: DownstreamAttempt, outcome: DownstreamOutcome | None) -> bool:
        return (isinstance(outcome, DownstreamOutcome) and outcome.status in ("SUCCEEDED", "FAILED")
                and isinstance(outcome.amount, Decimal) and outcome.amount.is_finite()
                and outcome.order_id == attempt.order_id and outcome.amount == attempt.amount)

    def _record_execution(
        self, intent: ExecutionIntent, tool_name: str, result: dict, executed_at: datetime,
        decision_id: str, *, operation_id: str | None = None, operator_id: str | None = None,
        receipt: dict[str, str] | None = None,
    ) -> dict:
        status = "SUCCEEDED" if result["status"] == "SUCCEEDED" else "FAILED"
        evidence = {"action_hash": intent.action_hash, "tool_result": result}
        if receipt is not None:
            evidence["receipt"] = receipt
        record = ExecutionRecord(
            organization_id=intent.organization_id,
            agent_id=intent.agent_id,
            tool_name=tool_name,
            idempotency_key=intent.idempotency_key,
            status=status,
            result=evidence,
            created_at=executed_at,
        )
        self.db.add(record)
        self.db.flush()
        intent.execution_id = record.id
        append_audit(self.db, intent.organization_id, {
            "event": "tool_executed",
            "execution_id": record.id,
            "tool_name": tool_name,
            "status": status,
            "decision_id": decision_id,
            **({"operation_id": operation_id} if operation_id else {}),
            **(receipt or {}),
            **({"operator_id": operator_id} if operator_id else {}),
        })
        return {"execution_status": status, "decision": "ALLOW", "execution_id": record.id, "execution": result}

    def _fingerprint(
        self, organization_id: str, agent_id: str, session_id: str, tool_name: str, parameters: dict, policy_version: list | None
    ) -> str:
        payload = {
            "organization_id": organization_id,
            "agent_id": agent_id,
            "session_id": session_id,
            "tool_name": tool_name,
            "parameters": parameters,
            "policy_version": policy_version,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _record_decision(
        self,
        started: float,
        organization_id: str,
        agent_id: str,
        session_id: str,
        tool_name: str,
        parameters: dict,
        decision: str,
        reason_codes: list[str],
        explanation: str,
        policy_version: str,
        *, contract: ToolContract | None = None,
    ) -> dict:
        latency = int((time.perf_counter() - started) * 1000)
        record = VerificationDecision(
            organization_id=organization_id,
            agent_id=agent_id,
            session_id=session_id,
            tool_name=tool_name,
            action_parameters=parameters if decision != "BLOCK" else {},
            decision=decision,
            reason_codes=reason_codes,
            explanation=explanation,
            policy_version=policy_version,
            latency_ms=latency,
        )
        self.db.add(record)
        self.db.flush()
        audit = append_audit(self.db, organization_id, {
            "event": "verification",
            "decision_id": record.id,
            "decision": decision,
            "tool_name": tool_name,
            **({"tool_version": contract.version, "side_effect": contract.side_effect.value,
                "policy_version": policy_version, "reason_codes": reason_codes} if contract else {}),
        })
        return {
            "decision_id": record.id,
            "audit_reference": audit.id,
            "decision": decision,
            "risk_classification": "HIGH" if decision == "BLOCK" else "MEDIUM" if decision == "REQUIRE_APPROVAL" else "LOW",
            "reason_codes": reason_codes,
            "explanation": explanation,
            "policy_version": policy_version,
            "timestamp": record.created_at.isoformat(),
            "processing_latency_ms": latency,
        }
