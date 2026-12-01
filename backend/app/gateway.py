import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import bcrypt
from sqlalchemy.orm import Session

from .audit import append_audit
from .environment import SyntheticRefundEnvironment
from .models import (
    Agent,
    ApprovalRequest,
    ExecutionRecord,
    Policy,
    RegisteredTool,
    VerificationDecision,
)
from .policies import PolicyEngine


class Gateway:
    def __init__(self, db: Session, environment: SyntheticRefundEnvironment) -> None:
        self.db = db
        self.environment = environment
        self.policy_engine = PolicyEngine()

    def authenticate(self, organization_id: str, agent_id: str, credential: str) -> Agent | None:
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
        try:
            if bcrypt.checkpw(credential.encode("utf-8"), agent.credential_hash.encode("utf-8")):
                return agent
        except ValueError:
            return None
        return None

    def verify(self, organization_id: str, agent_id: str, session_id: str, tool_name: str, parameters: dict) -> dict:
        started = time.perf_counter()
        agent = self.db.query(Agent).filter(
            Agent.id == agent_id,
            Agent.organization_id == organization_id,
            Agent.active.is_(True),
        ).first()
        if agent is None:
            return self._record_decision(
                started, organization_id, agent_id, session_id, tool_name, parameters,
                "BLOCK", ["INVALID_OR_INACTIVE_AGENT"], "The agent identity is unknown or inactive.",
                "none",
            )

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
            )

        policy = (
            self.db.query(Policy)
            .filter(Policy.organization_id == organization_id, Policy.active.is_(True))
            .filter((Policy.agent_id == agent_id) | (Policy.agent_id.is_(None)))
            .order_by(Policy.agent_id.desc(), Policy.id.desc())
            .first()
        )
        if policy is None:
            return self._record_decision(
                started, organization_id, agent_id, session_id, tool_name, parameters,
                "BLOCK", ["POLICY_NOT_FOUND"], "No recognized policy is applicable.",
                "none",
            )

        result = self.policy_engine.evaluate(policy, agent_id, tool_name, parameters)
        decision = self._record_decision(
            started, organization_id, agent_id, session_id, tool_name, parameters,
            result["decision"], result["reason_codes"], result["explanation"], policy.version,
        )

        if decision["decision"] == "REQUIRE_APPROVAL":
            fingerprint = self._fingerprint(
                organization_id, agent_id, session_id, tool_name, parameters, policy.version
            )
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
            self.db.commit()
            self.db.refresh(approval)
            decision["approval_id"] = approval.id
            append_audit(self.db, organization_id, {
                "event": "approval_requested",
                "approval_id": approval.id,
                "decision_id": decision["decision_id"],
            })
        return decision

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
        agent = self.authenticate(organization_id, agent_id, credential)
        if agent is None:
            return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["INVALID_CREDENTIAL"]}

        existing = (
            self.db.query(ExecutionRecord)
            .filter(
                ExecutionRecord.organization_id == organization_id,
                ExecutionRecord.idempotency_key == idempotency_key,
            )
            .first()
        )
        if existing:
            return {"execution_status": existing.status, "decision": "ALLOW", "execution": existing.result}

        decision = self.verify(organization_id, agent_id, session_id, tool_name, parameters)
        if decision["decision"] == "REQUIRE_APPROVAL":
            if not approval_id:
                append_audit(self.db, organization_id, {"event": "execution_blocked", "reason": "APPROVAL_REQUIRED"})
                return {"execution_status": "BLOCKED", "decision": "REQUIRE_APPROVAL", "approval_id": decision["approval_id"]}

            policy = self.db.query(Policy).filter(
                Policy.organization_id == organization_id,
                Policy.version == decision["policy_version"],
                Policy.active.is_(True),
            ).first()
            if policy is None:
                return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["POLICY_NOT_FOUND"]}
            expected = self._fingerprint(
                organization_id, agent_id, session_id, tool_name, parameters, decision["policy_version"]
            )
            approval = self.db.query(ApprovalRequest).filter(
                ApprovalRequest.id == approval_id,
                ApprovalRequest.organization_id == organization_id,
                ApprovalRequest.status == "APPROVED",
            ).first()
            expires = approval.expires_at if approval else None
            if (
                approval is None
                or approval.action_fingerprint != expected
                or approval.consumed_at is not None
                or expires is None
                or expires.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc)
            ):
                append_audit(self.db, organization_id, {"event": "execution_blocked", "reason": "INVALID_APPROVAL"})
                return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["INVALID_APPROVAL"]}
            approval.consumed_at = datetime.now(timezone.utc)

        if decision["decision"] != "ALLOW" and decision["decision"] != "REQUIRE_APPROVAL":
            append_audit(self.db, organization_id, {"event": "execution_blocked", "decision_id": decision["decision_id"]})
            return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": decision["reason_codes"]}

        if tool_name == "issue_refund":
            amount = str(parameters.get("amount", ""))
            result = self.environment.execute_refund(str(parameters.get("order_id", "")), amount)
        else:
            return {"execution_status": "BLOCKED", "decision": "BLOCK", "reason_codes": ["UNSUPPORTED_TOOL"]}

        status = "SUCCEEDED" if result["status"] == "SUCCEEDED" else "FAILED"
        record = ExecutionRecord(
            organization_id=organization_id,
            agent_id=agent_id,
            tool_name=tool_name,
            idempotency_key=idempotency_key,
            status=status,
            result=result,
        )
        self.db.add(record)
        self.db.commit()
        append_audit(self.db, organization_id, {
            "event": "tool_executed",
            "tool_name": tool_name,
            "status": status,
            "decision_id": decision["decision_id"],
        })
        return {"execution_status": status, "decision": "ALLOW", "execution": result}

    def approve(self, organization_id: str, approval_id: str) -> ApprovalRequest | None:
        approval = self.db.query(ApprovalRequest).filter(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.organization_id == organization_id,
            ApprovalRequest.status == "PENDING",
        ).first()
        if approval is None:
            return None
        if approval.expires_at.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc):
            approval.status = "EXPIRED"
            self.db.commit()
            return None
        approval.status = "APPROVED"
        approval.decision_comment = "Approved by authorized reviewer"
        self.db.commit()
        append_audit(self.db, organization_id, {"event": "approval_approved", "approval_id": approval_id})
        return approval

    def _fingerprint(
        self, organization_id: str, agent_id: str, session_id: str, tool_name: str, parameters: dict, policy_version: str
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
            action_parameters=parameters,
            decision=decision,
            reason_codes=reason_codes,
            explanation=explanation,
            policy_version=policy_version,
            latency_ms=latency,
        )
        self.db.add(record)
        self.db.commit()
        self.db.refresh(record)
        append_audit(self.db, organization_id, {
            "event": "verification",
            "decision_id": record.id,
            "decision": decision,
            "tool_name": tool_name,
        })
        return {
            "decision_id": record.id,
            "decision": decision,
            "risk_classification": "HIGH" if decision == "BLOCK" else "MEDIUM" if decision == "REQUIRE_APPROVAL" else "LOW",
            "reason_codes": reason_codes,
            "explanation": explanation,
            "policy_version": policy_version,
            "timestamp": record.created_at.isoformat(),
            "processing_latency_ms": latency,
        }
