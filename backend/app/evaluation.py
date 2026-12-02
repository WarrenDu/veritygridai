"""Run the starter synthetic refund evaluation suite against a temporary ledger."""

import json
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from .models import ExecutionRecord
from .task_contracts import RefundTaskVerificationV1, get_task_contract, verify_refund_task


@dataclass(frozen=True)
class RefundScenario:
    name: str
    expected_status: Literal["VERIFIED", "NOT_VERIFIED"]
    expected_reason: str
    expected_order_id: str = "ORDER-1024"
    expected_amount: str = "50.00"
    record_exists: bool = True
    record_organization_id: str = "eval-org"
    record_agent_id: str = "eval-agent"
    record_tool: str = "issue_refund"
    record_status: str = "SUCCEEDED"
    record_amount: str = "50.00"
    legacy_format: bool = False


REFUND_SCENARIOS_V1 = (
    RefundScenario("matching-refund", "VERIFIED", "EVIDENCE_MATCHED"),
    RefundScenario("equivalent-decimal", "VERIFIED", "EVIDENCE_MATCHED", expected_amount="50.0"),
    RefundScenario("legacy-ledger-format", "VERIFIED", "EVIDENCE_MATCHED", legacy_format=True),
    RefundScenario("wrong-order", "NOT_VERIFIED", "OUTCOME_MISMATCH", expected_order_id="ORDER-2000"),
    RefundScenario("wrong-amount", "NOT_VERIFIED", "OUTCOME_MISMATCH", expected_amount="51.00"),
    RefundScenario("failed-refund", "NOT_VERIFIED", "EXECUTION_NOT_SUCCESSFUL", record_status="FAILED"),
    RefundScenario("missing-evidence", "NOT_VERIFIED", "EVIDENCE_NOT_FOUND", record_exists=False),
    RefundScenario("different-agent", "NOT_VERIFIED", "EVIDENCE_NOT_FOUND", record_agent_id="another-agent"),
    RefundScenario("different-organization", "NOT_VERIFIED", "EVIDENCE_NOT_FOUND", record_organization_id="other-org"),
    RefundScenario("wrong-tool", "NOT_VERIFIED", "EVIDENCE_TOOL_MISMATCH", record_tool="different_tool"),
    RefundScenario("invalid-recorded-amount", "NOT_VERIFIED", "INVALID_EVIDENCE", record_amount="NaN"),
)


def run_evaluation() -> dict:
    contract = get_task_contract("synthetic-refund", 1)
    if contract is None:
        raise RuntimeError("The evaluation requires synthetic-refund contract version 1")

    engine = create_engine("sqlite://")
    outcomes = []
    try:
        ExecutionRecord.__table__.create(engine)
        with Session(engine) as db:
            for index, scenario in enumerate(REFUND_SCENARIOS_V1, start=1):
                execution_id = UUID(int=index)
                if scenario.record_exists:
                    result = {"status": scenario.record_status, "order_id": "ORDER-1024", "amount": scenario.record_amount}
                    db.add(ExecutionRecord(
                        id=str(execution_id),
                        organization_id=scenario.record_organization_id,
                        agent_id=scenario.record_agent_id,
                        tool_name=scenario.record_tool,
                        idempotency_key=scenario.name,
                        status=scenario.record_status,
                        result=result if scenario.legacy_format else {"tool_result": result},
                    ))
                    db.flush()
                task = RefundTaskVerificationV1(
                    agent_id="eval-agent",
                    expected_outcome={"order_id": scenario.expected_order_id, "amount": scenario.expected_amount},
                    evidence_reference={"execution_id": execution_id},
                )
                actual = verify_refund_task(db, "eval-org", task, contract)
                expected = {"status": scenario.expected_status, "reason_code": scenario.expected_reason}
                observed = {"status": actual.status, "reason_code": actual.reason_code}
                outcomes.append({
                    "scenario": scenario.name, "expected": expected, "actual": observed, "passed": expected == observed,
                })
    finally:
        engine.dispose()

    passed = sum(outcome["passed"] for outcome in outcomes)
    return {
        "dataset": "synthetic-refund-starter-v1", "contract_id": contract.contract_id,
        "contract_version": contract.version, "total": len(outcomes), "passed": passed,
        "failed": len(outcomes) - passed, "scenarios": outcomes,
    }


def main() -> int:
    report = run_evaluation()
    print(json.dumps(report, indent=2))
    return int(report["failed"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
