from typing import Any

from pydantic import BaseModel, Field


class AgentCreate(BaseModel):
    organization_id: str
    name: str
    credential: str = Field(min_length=16)


class VerificationRequest(BaseModel):
    organization_id: str
    agent_id: str
    session_id: str
    tool_name: str
    parameters: dict[str, Any]
    target_resource: str | None = None


class ExecutionRequest(VerificationRequest):
    credential: str = Field(min_length=16)
    idempotency_key: str = Field(min_length=1)
    approval_id: str | None = None


class DecisionResponse(BaseModel):
    decision_id: str
    decision: str
    risk_classification: str
    reason_codes: list[str]
    explanation: str
    policy_version: str
    timestamp: str
    processing_latency_ms: int
    approval_id: str | None = None
