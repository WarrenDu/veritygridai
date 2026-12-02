import hashlib
import json
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import bcrypt
from sqlalchemy.orm import Session

from .audit import append_audit
from .controls import read_organization_control
from .credentials import Scope, grant_allows
from .environment import SyntheticRefundEnvironment
from .models import (
    Agent,
    ApprovalRequest,
    CredentialGrant,
    ExecutionRecord,
    Policy,
    RegisteredTool,
    VerificationDecision,
    utcnow,
)
from .policies import PolicyEngine


class Gateway:
    def __init__(
        self, db: Session, environment: SyntheticRefundEnvironment,
        *, check_rate_limit: Callable[[str, str, Scope], None] | None = None,
    ) -> None:
        self.db = db
        self.environment = environment
        self.policy_engine = PolicyEngine()
        self.check_rate_limit = check_rate_limit

    def authenticate(self, organization_id: str, agent_id: str, credential: str, scope: Scope) -> Agent | None:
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
        try:
            valid = bcrypt.checkpw(credential.encode("utf-8"), agent.credential_hash.encode("utf-8"))
        except ValueError:
            return None
        if not valid:
            return None
        if self.check_rate_limit is not None:
            self.check_rate_limit(agent.organization_id, agent.id, scope)
        return agent

    def verify(
        self, organization_id: str, agent_id: str, session_id: str, tool_name: str, parameters: dict,
        *, create_approval: bool = False,
    ) -> dict:
        decision, _ = self._verify(
            organization_id, agent_id, session_id, tool_name, parameters, create_approval=create_approval,
        )
        return decision

    def _verify(
        self, organization_id: str, agent_id: str, session_id: str, tool_name: str, parameters: dict,
        *, create_approval: bool = False,
    ) -> tuple[dict, str | None]:
        started = time.perf_counter()
        agent = self.db.query(Agent).filter(
            Agent.id == agent_id,
            Agent.organization_id == organization_id,
            Agent.active.is_(True),
            Agent.disabled_at.is_(None),
        ).first()
        if agent is None:
            return self._record_decision(
                started, organization_id, agent_id, session_id, tool_name, parameters,
                "BLOCK", ["INVALID_OR_INACTIVE_AGENT"], "The agent identity is unknown or inactive.",
                "none",
            ), None

        control = read_organization_control(self.db, organization_id)
        if control is None:
            return self._record_decision(
                started, organization_id, agent_id, session_id, tool_name, parameters,
                "BLOCK", ["ORGANIZATION_CONTROL_UNAVAILABLE"], "Organization execution controls are unavailable.",
                "none",
            ), None
        if control.execution_paused:
            return self._record_decision(
                started, organization_id, agent_id, session_id, tool_name, parameters,
                "BLOCK", ["ORGANIZATION_PAUSED"], "The organization has paused protected execution.",
                "none",
            ), None

        tool = self.db.query(RegisteredTool).filter(
            RegisteredTool.organization_id == organization_id,
            RegisteredTool.name == tool_name,
            RegisteredTool.active.is_(True),
        ).first()
        if tool is None:
            return self._record_decision(
                started, organization_id, agent_id, session_id, tool_name, parameters,
                "BLOCK", ["UNREGISTERED_TOOL"], "The tool is not registered or enabled.",
                "none",
            ), None

        policies = (
            self.db.query(Policy)
            .filter(Policy.organization_id == organization_id, Policy.active.is_(True))
            .filter((Policy.agent_id == agent_id) | (Policy.agent_id.is_(None)))
            .all()
        )
        if len(policies) != 1:
            return self._record_decision(
                started, organization_id, agent_id, session_id, tool_name, parameters,
                "BLOCK", ["POLICY_NOT_FOUND"], "Exactly one recognized policy must apply.",
                "none",
            ), None

        policy = policies[0]
        result = self.policy_engine.evaluate(policy, agent_id, tool_name, parameters)
        decision = self._record_decision(
            started, organization_id, agent_id, session_id, tool_name, parameters,
            result["decision"], result["reason_codes"], result["explanation"], policy.version,
        )

        if decision["decision"] != "REQUIRE_APPROVAL":
            return decision, None

        fingerprint = self._fingerprint(
            organization_id, agent_id, session_id, tool_name, parameters,
            [policy.version, policy.rules, agent.credential_hash, tool.version, control.version],
        )
        if create_approval:
            approval = ApprovalRequest(
                organization_id=organization_id,
                agent_id=agent_id,
                session_id=session_id,
                tool_name=tool_name,
                action_parameters=parameters,
                action_fingerprint=fingerprint,
                policy_version=policy.version,
                status="PENDING",
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
            )
            self.db.add(approval)
            self.db.flush()
            decision["approval_id"] = approval.id
            append_audit(self.db, organization_id, {
                "event": "approval_requested",
                "approval_id": approval.id,
                "decision_id": decision["decision_id"],
            })
        return decision, fingerprint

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
    ) -> dict:
        agent = self.authenticate(organization_id, agent_id, credential, "execute")
        if agent is None:
            return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["INVALID_CREDENTIAL"]}

        action_hash = self._fingerprint(organization_id, agent_id, session_id, tool_name, parameters, None)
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
                return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["IDEMPOTENCY_CONFLICT"]}
            return {
                "execution_status": existing.status, "decision": "ALLOW",
                "execution_id": existing.id, "execution": existing.result["tool_result"],
            }

        decision, expected_approval = self._verify(
            organization_id, agent_id, session_id, tool_name, parameters, create_approval=approval_id is None
        )
        if approval_id is not None and decision["decision"] == "ALLOW":
            append_audit(self.db, organization_id, {
                "event": "execution_blocked", "reason": "INVALID_APPROVAL", "decision_id": decision["decision_id"],
            })
            return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["INVALID_APPROVAL"]}
        if decision["decision"] == "REQUIRE_APPROVAL":
            if not approval_id:
                append_audit(self.db, organization_id, {"event": "execution_blocked", "reason": "APPROVAL_REQUIRED"})
                return {"execution_status": "BLOCKED", "decision": "REQUIRE_APPROVAL", "approval_id": decision["approval_id"]}

            approval = self.db.query(ApprovalRequest).filter(
                ApprovalRequest.id == approval_id,
                ApprovalRequest.organization_id == organization_id,
                ApprovalRequest.status == "APPROVED",
            ).first()
            expires = approval.expires_at if approval else None
            if (
                approval is None
                or approval.action_fingerprint != expected_approval
                or approval.consumed_at is not None
                or expires is None
                or expires.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc)
            ):
                append_audit(self.db, organization_id, {"event": "execution_blocked", "reason": "INVALID_APPROVAL"})
                return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["INVALID_APPROVAL"]}

        if decision["decision"] != "ALLOW" and decision["decision"] != "REQUIRE_APPROVAL":
            append_audit(self.db, organization_id, {
                "event": "execution_blocked", "decision_id": decision["decision_id"],
                "reason_codes": decision["reason_codes"],
            })
            return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": decision["reason_codes"]}

        if tool_name == "issue_refund":
            amount = str(parameters.get("amount", ""))
            refund_amount = Decimal(amount)
            policy = self.db.query(Policy).filter_by(
                organization_id=organization_id, version=decision["policy_version"]
            ).one()
            prior = self.db.query(ExecutionRecord).filter_by(
                organization_id=organization_id, tool_name=tool_name, status="SUCCEEDED"
            ).all()
            executed_at = utcnow()
            today = executed_at.date()
            month_start = today.replace(day=1)
            monthly_limit = policy.rules.get("monthly_limit")
            order_id = parameters["order_id"]
            order_total = Decimal(0)
            daily_total = Decimal(0)
            monthly_total = Decimal(0)
            duplicate = False
            for execution in prior:
                refund = execution.result.get("tool_result", execution.result)
                previous_amount = Decimal(refund["amount"])
                if refund["order_id"] == order_id:
                    order_total += previous_amount
                    duplicate |= previous_amount == refund_amount
                if execution.agent_id == agent_id:
                    timestamp = execution.created_at
                    if timestamp.tzinfo is not None:
                        timestamp = timestamp.astimezone(timezone.utc)
                    execution_day = timestamp.date()
                    if execution_day == today:
                        daily_total += previous_amount
                    if monthly_limit is not None and month_start <= execution_day <= today:
                        monthly_total += previous_amount
            budget_block = None
            if daily_total + refund_amount > Decimal(policy.rules["daily_limit"]):
                budget_block = "DAILY_LIMIT_EXCEEDED"
            elif monthly_limit is not None and monthly_total + refund_amount > Decimal(monthly_limit):
                budget_block = "MONTHLY_LIMIT_EXCEEDED"
            if budget_block is not None:
                append_audit(self.db, organization_id, {
                    "event": "execution_blocked", "reason": budget_block,
                    "decision_id": decision["decision_id"],
                })
                return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": [budget_block]}
            if decision["decision"] == "REQUIRE_APPROVAL":
                approval.consumed_at = utcnow()
            if duplicate:
                result = {"status": "FAILED", "reason": "DUPLICATE_REFUND"}
            else:
                result = self.environment.execute_refund(order_id, amount, order_total)
        else:
            return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["UNSUPPORTED_TOOL"]}

        status = "SUCCEEDED" if result["status"] == "SUCCEEDED" else "FAILED"
        record = ExecutionRecord(
            organization_id=organization_id,
            agent_id=agent_id,
            tool_name=tool_name,
            idempotency_key=idempotency_key,
            status=status,
            result={"action_hash": action_hash, "tool_result": result},
            created_at=executed_at,
        )
        self.db.add(record)
        self.db.flush()
        append_audit(self.db, organization_id, {
            "event": "tool_executed",
            "tool_name": tool_name,
            "status": status,
            "decision_id": decision["decision_id"],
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
