from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from .credentials import CredentialOptions


class AgentCreate(BaseModel):
    organization_id: str
    name: str
    credential: str = Field(min_length=16)
    credential_options: CredentialOptions = Field(default_factory=CredentialOptions)


class VerificationRequest(BaseModel):
    organization_id: str
    agent_id: str
    session_id: str
    tool_name: str
    parameters: dict[str, Any]
    target_resource: str | None = None

    @model_validator(mode="after")
    def validate_target(self):
        if self.target_resource is not None and self.target_resource != self.parameters.get("order_id"):
            raise ValueError("Target resource must match the order identifier")
        return self


class ExecutionRequest(VerificationRequest):
    credential: str = Field(min_length=16)
    idempotency_key: str = Field(min_length=1)
    approval_id: str | None = None
    request_read_approval: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def validate_read_review(self):
        if self.request_read_approval and (self.tool_name != "get_order_status" or self.approval_id is not None):
            raise ValueError("Request review only for an order read without an approval ID")
        return self


class SimulationResponse(BaseModel):
    mode: Literal["SIMULATION"]
    decision: Literal["ALLOW", "BLOCK", "REQUIRE_APPROVAL"]
    reason_codes: list[str]
    explanation: str
    policy_version: str
    tool_version: str | None
    side_effect: str | None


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
