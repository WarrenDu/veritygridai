from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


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
