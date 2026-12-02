import json

from fastapi.testclient import TestClient

from app import evaluation
from app.main import app


def test_expanded_evaluation_matches_expected_results():
    report = evaluation.run_evaluation()
    assert report["dataset"] == "synthetic-refund-expanded-v1"
    assert report["contract_version"] == 1
    assert report["total"] == report["passed"] == 50
    assert len({scenario["scenario"] for scenario in report["scenarios"]}) == 50
    assert report["failed"] == 0
    assert {scenario["expected"]["status"] for scenario in report["scenarios"]} == {"VERIFIED", "NOT_VERIFIED"}


def test_evaluation_cli_fails_on_reason_mismatch(monkeypatch, capsys):
    verify = evaluation.verify_refund_task

    def wrong_reason(*args):
        result = verify(*args)
        if result.reason_code == "OUTCOME_MISMATCH":
            return result.model_copy(update={"reason_code": "INVALID_EVIDENCE"})
        return result

    monkeypatch.setattr(evaluation, "verify_refund_task", wrong_reason)
    assert evaluation.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report["failed"] == 7
    failed = [scenario for scenario in report["scenarios"] if not scenario["passed"]]
    assert [scenario["scenario"] for scenario in failed] == [
        "wrong-order",
        "wrong-amount",
        "one-cent-too-low",
        "one-cent-too-high",
        "different-order-padding",
        "both-outcome-fields-differ",
        "legacy-outcome-mismatch",
    ]
    assert all(scenario["actual"]["status"] == "NOT_VERIFIED" for scenario in failed)


def test_refund_evaluation_endpoint_requires_tenant_admin(monkeypatch):
    token = "synthetic-evaluation-admin-123456"
    monkeypatch.delenv("VERITYGRID_OPERATOR_IDENTITIES", raising=False)
    monkeypatch.setenv("VERITYGRID_DEMO_ADMIN_TOKEN", token)
    headers = {"Authorization": f"Bearer {token}"}
    path = "/api/v1/evaluations/synthetic-refund"
    tenant = {"organization_id": "demo-org"}
    api = TestClient(app)

    assert api.post(path, params=tenant).status_code == 401
    assert api.post(path, params={"organization_id": "other-org"}, headers=headers).status_code == 401
    response = api.post(path, params=tenant, headers=headers)
    assert response.status_code == 200
    assert response.json() == evaluation.run_evaluation()
