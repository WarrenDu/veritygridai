"""Run the synthetic refund evaluation suite against a temporary ledger."""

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
    record_order_id: str | int = "ORDER-1024"
    record_amount: str | int = "50.00"
    legacy_format: bool = False
    stored_result: dict | list | None = None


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
    RefundScenario("minimum-cent", "VERIFIED", "EVIDENCE_MATCHED", expected_amount="0.01", record_amount="0.01"),
    RefundScenario(
        "maximum-contract-amount", "VERIFIED", "EVIDENCE_MATCHED",
        expected_amount="999999999.99", record_amount="999999999.99",
    ),
    RefundScenario("whole-recorded-amount", "VERIFIED", "EVIDENCE_MATCHED", record_amount="50"),
    RefundScenario("whole-expected-amount", "VERIFIED", "EVIDENCE_MATCHED", expected_amount="50"),
    RefundScenario("leading-zeros-in-amount", "VERIFIED", "EVIDENCE_MATCHED", record_amount="000000050.00"),
    RefundScenario("fractional-amount", "VERIFIED", "EVIDENCE_MATCHED", expected_amount="12.30", record_amount="12.3"),
    RefundScenario(
        "shortest-order-id", "VERIFIED", "EVIDENCE_MATCHED",
        expected_order_id="ORDER-0", record_order_id="ORDER-0",
    ),
    RefundScenario(
        "longest-order-id", "VERIFIED", "EVIDENCE_MATCHED",
        expected_order_id="ORDER-123456789012", record_order_id="ORDER-123456789012",
    ),
    RefundScenario(
        "leading-zeros-in-order-id", "VERIFIED", "EVIDENCE_MATCHED",
        expected_order_id="ORDER-001024", record_order_id="ORDER-001024",
    ),
    RefundScenario("one-cent-too-low", "NOT_VERIFIED", "OUTCOME_MISMATCH", record_amount="49.99"),
    RefundScenario("one-cent-too-high", "NOT_VERIFIED", "OUTCOME_MISMATCH", record_amount="50.01"),
    RefundScenario("different-order-padding", "NOT_VERIFIED", "OUTCOME_MISMATCH", record_order_id="ORDER-001024"),
    RefundScenario(
        "both-outcome-fields-differ", "NOT_VERIFIED", "OUTCOME_MISMATCH",
        record_order_id="ORDER-2000", record_amount="10.00",
    ),
    RefundScenario("legacy-outcome-mismatch", "NOT_VERIFIED", "OUTCOME_MISMATCH", legacy_format=True, record_amount="49.99"),
    RefundScenario(
        "wrong-agent-and-organization", "NOT_VERIFIED", "EVIDENCE_NOT_FOUND",
        record_agent_id="another-agent", record_organization_id="other-org",
    ),
    RefundScenario("agent-id-case-mismatch", "NOT_VERIFIED", "EVIDENCE_NOT_FOUND", record_agent_id="Eval-agent"),
    RefundScenario("organization-id-case-mismatch", "NOT_VERIFIED", "EVIDENCE_NOT_FOUND", record_organization_id="Eval-org"),
    RefundScenario(
        "scope-precedes-tool-check", "NOT_VERIFIED", "EVIDENCE_NOT_FOUND",
        record_organization_id="other-org", record_tool="different_tool",
    ),
    RefundScenario(
        "tool-precedes-status-check", "NOT_VERIFIED", "EVIDENCE_TOOL_MISMATCH",
        record_tool="different_tool", record_status="FAILED",
    ),
    RefundScenario(
        "failed-record-with-success-payload", "NOT_VERIFIED", "EXECUTION_NOT_SUCCESSFUL",
        record_status="FAILED", stored_result={"status": "SUCCEEDED", "order_id": "ORDER-1024", "amount": "50.00"},
    ),
    RefundScenario(
        "failure-status-in-payload", "NOT_VERIFIED", "INVALID_EVIDENCE",
        stored_result={"tool_result": {"status": "FAILED", "order_id": "ORDER-1024", "amount": "50.00"}},
    ),
    RefundScenario(
        "missing-payload-status", "NOT_VERIFIED", "INVALID_EVIDENCE",
        stored_result={"order_id": "ORDER-1024", "amount": "50.00"},
    ),
    RefundScenario("wrapped-null-result", "NOT_VERIFIED", "INVALID_EVIDENCE", stored_result={"tool_result": None}),
    RefundScenario("wrapped-list-result", "NOT_VERIFIED", "INVALID_EVIDENCE", stored_result={"tool_result": []}),
    RefundScenario("top-level-list-result", "NOT_VERIFIED", "INVALID_EVIDENCE", stored_result=[]),
    RefundScenario(
        "wrapped-result-takes-precedence", "NOT_VERIFIED", "INVALID_EVIDENCE",
        stored_result={"tool_result": {}, "status": "SUCCEEDED", "order_id": "ORDER-1024", "amount": "50.00"},
    ),
    RefundScenario(
        "missing-recorded-order-id", "NOT_VERIFIED", "INVALID_EVIDENCE",
        stored_result={"status": "SUCCEEDED", "amount": "50.00"},
    ),
    RefundScenario(
        "missing-recorded-amount", "NOT_VERIFIED", "INVALID_EVIDENCE",
        stored_result={"status": "SUCCEEDED", "order_id": "ORDER-1024"},
    ),
    RefundScenario("lowercase-order-prefix", "NOT_VERIFIED", "INVALID_EVIDENCE", record_order_id="order-1024"),
    RefundScenario("order-id-too-long", "NOT_VERIFIED", "INVALID_EVIDENCE", record_order_id="ORDER-1234567890123"),
    RefundScenario("order-id-without-digits", "NOT_VERIFIED", "INVALID_EVIDENCE", record_order_id="ORDER-"),
    RefundScenario("numeric-order-id", "NOT_VERIFIED", "INVALID_EVIDENCE", record_order_id=1024),
    RefundScenario("zero-refund", "NOT_VERIFIED", "INVALID_EVIDENCE", record_amount="0.00"),
    RefundScenario("negative-refund", "NOT_VERIFIED", "INVALID_EVIDENCE", record_amount="-50.00"),
    RefundScenario("too-many-fractional-digits", "NOT_VERIFIED", "INVALID_EVIDENCE", record_amount="50.000"),
    RefundScenario("too-many-integer-digits", "NOT_VERIFIED", "INVALID_EVIDENCE", record_amount="1000000000.00"),
    RefundScenario("scientific-notation-refund", "NOT_VERIFIED", "INVALID_EVIDENCE", record_amount="5e1"),
    RefundScenario("numeric-refund", "NOT_VERIFIED", "INVALID_EVIDENCE", record_amount=50),
    RefundScenario(
        "invalid-evidence-precedes-outcome-check", "NOT_VERIFIED", "INVALID_EVIDENCE",
        record_amount="0.00", expected_order_id="ORDER-2000",
    ),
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
                    tool_result = {
                        "status": scenario.record_status,
                        "order_id": scenario.record_order_id,
                        "amount": scenario.record_amount,
                    }
                    result = scenario.stored_result
                    if result is None:
                        result = tool_result if scenario.legacy_format else {"tool_result": tool_result}
                    db.add(ExecutionRecord(
                        id=str(execution_id),
                        organization_id=scenario.record_organization_id,
                        agent_id=scenario.record_agent_id,
                        tool_name=scenario.record_tool,
                        idempotency_key=scenario.name,
                        status=scenario.record_status,
                        result=result,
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
        "dataset": "synthetic-refund-expanded-v1", "contract_id": contract.contract_id,
        "contract_version": contract.version, "total": len(outcomes), "passed": passed,
        "failed": len(outcomes) - passed, "scenarios": outcomes,
    }


def main() -> int:
    report = run_evaluation()
    print(json.dumps(report, indent=2))
    return int(report["failed"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
