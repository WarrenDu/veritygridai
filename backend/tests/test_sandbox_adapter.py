from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.downstream import DownstreamUnavailable
from app.refund_sandbox import create_sandbox
from app.sandbox_adapter import SandboxRefundAdapter, configured_sandbox


TOKEN = "ac" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}
REFUND = {"organization_id": "org", "order_id": "ORDER-1024", "amount": "10.00"}


def test_sandbox_binds_operations_to_one_ledger_tenant_and_refund(tmp_path):
    path = tmp_path / "ledger.db"
    app = create_sandbox(path, TOKEN)
    operation = str(uuid4())
    route = f"/ledgers/{app.state.ledger_id}/refunds/{operation}"
    with TestClient(app) as api:
        assert api.put(route, headers={"Authorization": "Bearer other"}, json=REFUND).status_code == 401
        assert api.get(route, headers=AUTH, params={"organization_id": "org"}).status_code == 404
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: api.put(route, headers=AUTH, json=REFUND), range(4)))
        expected = {**REFUND, "ledger_id": app.state.ledger_id, "operation_id": operation, "status": "SUCCEEDED"}
        assert all(response.status_code == 200 and response.json() == expected for response in responses)

    with TestClient(create_sandbox(path, TOKEN)) as api:
        assert api.put(route, headers=AUTH, json=REFUND).json() == expected
        assert api.put(route, headers=AUTH, json={**REFUND, "amount": "1.00"}).status_code == 409
        assert api.put(route, headers=AUTH, json={**REFUND, "organization_id": "other"}).status_code == 404
        assert api.get(route, headers=AUTH, params={"organization_id": "other"}).status_code == 404
        assert api.get(route, headers=AUTH, params={"organization_id": "org"}).json() == expected
    with TestClient(create_sandbox(tmp_path / "replacement.db", TOKEN)) as api:
        assert api.put(route, headers=AUTH, json=REFUND).status_code == 404


def test_running_service_refuses_a_replaced_ledger(tmp_path):
    path = tmp_path / "ledger.db"
    app = create_sandbox(path, TOKEN)
    route = f"/ledgers/{app.state.ledger_id}/refunds/{uuid4()}"
    with TestClient(app) as api:
        path.rename(tmp_path / "original.db")
        create_sandbox(path, TOKEN)
        assert api.put(route, headers=AUTH, json=REFUND).status_code == 503
        assert api.get(route, headers=AUTH, params={"organization_id": "org"}).status_code == 503


def test_sandbox_requires_explicit_complete_local_configuration(monkeypatch):
    monkeypatch.delenv("VERITYGRID_OPERATOR_IDENTITIES", raising=False)
    monkeypatch.delenv("VERITYGRID_SANDBOX_TOKEN", raising=False)
    monkeypatch.delenv("VERITYGRID_SANDBOX_LEDGER_ID", raising=False)
    assert configured_sandbox() is None
    monkeypatch.setenv("VERITYGRID_SANDBOX_TOKEN", TOKEN)
    with pytest.raises(ValueError, match="LEDGER_ID"):
        configured_sandbox()
    ledger_id = str(uuid4())
    monkeypatch.setenv("VERITYGRID_SANDBOX_LEDGER_ID", ledger_id)
    assert configured_sandbox().adapter_id == f"local-sandbox:{ledger_id}"
    monkeypatch.setenv("VERITYGRID_SANDBOX_TOKEN", "invalid")
    with pytest.raises(ValueError, match="TOKEN"):
        configured_sandbox()
    monkeypatch.setenv("VERITYGRID_SANDBOX_TOKEN", TOKEN)
    monkeypatch.setenv("VERITYGRID_OPERATOR_IDENTITIES", "[]")
    with pytest.raises(ValueError, match="demo mode"):
        configured_sandbox()


def test_sandbox_only_accepts_matching_terminal_receipts(monkeypatch):
    ledger_id, operation = uuid4(), str(uuid4())
    adapter = SandboxRefundAdapter(ledger_id, TOKEN)
    receipt = {**REFUND, "operation_id": operation, "ledger_id": str(ledger_id), "status": "FAILED"}

    def respond(*args, **kwargs):
        return response

    monkeypatch.setattr(httpx, "request", respond)
    for code in (302, 401, 404, 409, 500):
        response = httpx.Response(code, json=receipt)
        assert adapter.lookup(operation, "org") is None
    for key in ("operation_id", "organization_id", "ledger_id"):
        response = httpx.Response(200, json={**receipt, key: "other"})
        assert adapter.lookup(operation, "org") is None
    for changes in ({"amount": "NaN"}, {"amount": 10}, {"status": "PENDING"}, {"unknown": 1}):
        response = httpx.Response(200, json={**receipt, **changes})
        with pytest.raises(DownstreamUnavailable):
            adapter.lookup(operation, "org")
    response = httpx.Response(200, content=b"truncated")
    with pytest.raises(DownstreamUnavailable):
        adapter.lookup(operation, "org")
    response = httpx.Response(200, json=receipt)
    outcome = adapter.lookup(operation, "org")
    assert outcome.status == "FAILED" and outcome.amount == Decimal("10.00")
