from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from app.main import app
from app.task_contracts import RefundEvidenceReferenceV1, RefundExpectationV1


@pytest.mark.parametrize("amount", ["0.00", "1.001", "1e2", "1.00\n", 1])
def test_refund_expectation_rejects_invalid_amounts(amount):
    with pytest.raises(ValidationError):
        RefundExpectationV1(order_id="ORDER-1024", amount=amount)


def test_contract_accepts_expected_refund_and_execution_reference():
    assert RefundExpectationV1(order_id="ORDER-1024", amount="50.00").amount == "50.00"
    execution_id = uuid4()
    assert RefundEvidenceReferenceV1(execution_id=str(execution_id)).execution_id == execution_id
    with pytest.raises(ValidationError):
        RefundEvidenceReferenceV1(execution_id=str(execution_id), status="SUCCEEDED")


def test_admin_can_read_exact_contract_version(monkeypatch):
    token = "synthetic-task-contract-admin-123456"
    monkeypatch.delenv("VERITYGRID_OPERATOR_IDENTITIES", raising=False)
    monkeypatch.setenv("VERITYGRID_DEMO_ADMIN_TOKEN", token)
    headers = {"Authorization": f"Bearer {token}"}
    base = "/api/v1/task-contracts/synthetic-refund/versions"
    tenant = {"organization_id": "demo-org"}
    # This read-only route does not require application startup or a database.
    api = TestClient(app)
    response = api.get(f"{base}/1", params=tenant, headers=headers)
    assert response.status_code == 200
    contract = response.json()
    assert (contract["contract_id"], contract["version"], contract["tool_name"]) == (
        "synthetic-refund", 1, "issue_refund",
    )
    assert contract["required_execution_status"] == "SUCCEEDED"
    assert contract["evidence_source"] == "gateway_execution_record"
    assert set(contract["expected_outcome_schema"]["required"]) == {"order_id", "amount"}
    assert contract["evidence_reference_schema"]["required"] == ["execution_id"]
    assert api.get(f"{base}/2", params=tenant, headers=headers).status_code == 404
    assert api.get(f"{base}/1", params=tenant).status_code == 401
    assert api.get(f"{base}/1", params={"organization_id": "other-org"}, headers=headers).status_code == 401
