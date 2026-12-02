from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ExecutionRecord


class RefundExpectationV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Keep published version 1 independent of future refund policy schema changes.
    order_id: Annotated[str, StringConstraints(strict=True, pattern=r"^ORDER-[0-9]{1,12}$")]
    amount: Annotated[
        str, StringConstraints(strict=True, pattern=r"^[0-9]{1,9}(\.[0-9]{1,2})?$"),
        Field(
            description="Positive refund amount as a decimal string.",
            json_schema_extra={"not": {"pattern": r"^0+(\.0+)?$"}},
        ),
    ]

    @field_validator("amount")
    @classmethod
    def require_positive_amount(cls, amount: str) -> str:
        if Decimal(amount) <= 0:
            raise ValueError("Refund amount must be positive")
        return amount


class RefundEvidenceReferenceV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    execution_id: UUID


class RefundTaskVerificationV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,35}$")]
    expected_outcome: RefundExpectationV1
    evidence_reference: RefundEvidenceReferenceV1


class TaskVerificationResult(BaseModel):
    contract_id: str
    version: int
    status: Literal["VERIFIED", "NOT_VERIFIED"]
    reason_code: str


class TaskContractDescription(BaseModel):
    contract_id: str
    version: int
    tool_name: str
    required_execution_status: Literal["SUCCEEDED"]
    evidence_source: Literal["gateway_execution_record"]
    expected_outcome_schema: dict[str, Any]
    evidence_reference_schema: dict[str, Any]
    checks: tuple[str, ...]


def get_task_contract(contract_id: str, version: int) -> TaskContractDescription | None:
    if (contract_id, version) != ("synthetic-refund", 1):
        return None
    return TaskContractDescription(
        contract_id=contract_id,
        version=version,
        tool_name="issue_refund",
        required_execution_status="SUCCEEDED",
        evidence_source="gateway_execution_record",
        expected_outcome_schema=RefundExpectationV1.model_json_schema(),
        evidence_reference_schema=RefundEvidenceReferenceV1.model_json_schema(),
        checks=(
            "Match the execution record's organization and agent to the task.",
            "Require a successful issue_refund execution.",
            "Match the recorded order identifier and compare refund amounts as decimals.",
        ),
    )


def check_refund_evidence(
    db: Session, organization_id: str, task: RefundTaskVerificationV1, contract: TaskContractDescription,
) -> str:
    record = db.scalar(select(ExecutionRecord).filter_by(
        id=str(task.evidence_reference.execution_id), organization_id=organization_id, agent_id=task.agent_id,
    ))
    if record is None:
        return "EVIDENCE_NOT_FOUND"
    if record.tool_name != contract.tool_name:
        return "EVIDENCE_TOOL_MISMATCH"
    if record.status != contract.required_execution_status:
        return "EXECUTION_NOT_SUCCESSFUL"

    # Older ledger entries store the tool result directly.
    if not isinstance(record.result, dict):
        return "INVALID_EVIDENCE"
    result = record.result.get("tool_result", record.result)
    if not isinstance(result, dict) or result.get("status") != contract.required_execution_status:
        return "INVALID_EVIDENCE"
    try:
        observed = RefundExpectationV1.model_validate({
            "order_id": result.get("order_id"), "amount": result.get("amount"),
        })
    except ValidationError:
        return "INVALID_EVIDENCE"
    if (observed.order_id != task.expected_outcome.order_id
            or Decimal(observed.amount) != Decimal(task.expected_outcome.amount)):
        return "OUTCOME_MISMATCH"
    return "EVIDENCE_MATCHED"


def verify_refund_task(
    db: Session, organization_id: str, task: RefundTaskVerificationV1, contract: TaskContractDescription,
) -> TaskVerificationResult:
    reason = check_refund_evidence(db, organization_id, task, contract)
    return TaskVerificationResult(
        contract_id=contract.contract_id, version=contract.version,
        status="VERIFIED" if reason == "EVIDENCE_MATCHED" else "NOT_VERIFIED", reason_code=reason,
    )
