import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.db import create_database_engine, get_db
from app.downstream import DownstreamUnavailable
from app.models import StripeTestEvent
from app.process_stripe_events import process_event
from app.stripe_events import MAX_EVENT_BYTES, configured_receiver, router
from app.stripe_test_refunds import StripeTestRefundAdapter


SECRET = "whsec_" + "a1" * 24
PATH = "/api/v1/webhooks/stripe-test"


def envelope(operation, **changes):
    refund = {
        "object": "refund", "id": "re_original", "charge": "ch_fixture", "currency": "usd",
        "status": "failed", "amount": 1, "metadata": {"veritygrid_operation": operation},
    }
    event = {"object": "event", "id": "evt_original", "type": "refund.failed", "livemode": False,
             "data": {"object": refund}, **changes}
    return json.dumps(event, indent=2).encode()


def signed(body, *, age=0, secret=SECRET):
    timestamp = str(int(time.time()) - age)
    signature = hmac.digest(secret.encode(), timestamp.encode() + b"." + body, "sha256").hex()
    return {"Stripe-Signature": f"t={timestamp},v1={signature}"}


@pytest.fixture
def receiver(monkeypatch):
    monkeypatch.delenv("VERITYGRID_OPERATOR_IDENTITIES", raising=False)
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_CHARGE", "ch_fixture")
    return configured_receiver()


@pytest.fixture
def inbox(receiver, tmp_path):
    engine = create_database_engine(f"sqlite:///{(tmp_path / 'events.db').as_posix()}")
    StripeTestEvent.__table__.create(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    app = FastAPI()
    app.state.stripe_receiver = receiver
    app.include_router(router)

    def database():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = database
    try:
        with TestClient(app) as api:
            yield api, sessions
    finally:
        engine.dispose()


def test_configuration_is_opt_in_and_rejects_deployment_or_partial_settings(receiver, monkeypatch):
    assert SECRET not in repr(receiver)
    monkeypatch.setenv("VERITYGRID_OPERATOR_IDENTITIES", "[]")
    with pytest.raises(ValueError, match="demo mode"):
        configured_receiver()
    monkeypatch.delenv("VERITYGRID_OPERATOR_IDENTITIES")
    monkeypatch.delenv("VERITYGRID_STRIPE_TEST_CHARGE")
    with pytest.raises(ValueError, match="charge"):
        configured_receiver()
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_WEBHOOK_SECRET", "wrong")
    with pytest.raises(ValueError, match="secret"):
        configured_receiver()
    monkeypatch.delenv("VERITYGRID_STRIPE_TEST_WEBHOOK_SECRET")
    assert configured_receiver() is None


def test_requires_fresh_signature_on_original_bytes(inbox):
    api, sessions = inbox
    body = envelope(str(uuid4()))
    header = signed(body)["Stripe-Signature"]
    for invalid in ("", header.replace("v1=", "v0="), header + ",t=1", "t=bad,v1=bad"):
        assert api.post(PATH, content=body, headers={"Stripe-Signature": invalid}).status_code == 400
    for headers in ({}, signed(body, secret="incorrect"), signed(body, age=310), signed(body, age=-310)):
        assert api.post(PATH, content=body, headers=headers).status_code == 400
    assert api.post(PATH, content=body + b" ", headers=signed(body)).status_code == 400
    assert api.post(PATH, content=b"x" * (MAX_EVENT_BYTES + 1), headers=signed(body)).status_code == 413
    with sessions() as db:
        assert db.query(StripeTestEvent).count() == 0
    # During secret rotation only one v1 signature has to match.
    rotated = header.replace(",v1=", ",v0=ignored,v1=" + "0" * 64 + ",v1=")
    assert api.post(PATH, content=body, headers={"Stripe-Signature": rotated}).status_code == 204


def test_only_signed_test_failures_for_bound_charge_are_queued(inbox):
    api, sessions = inbox
    operation = str(uuid4())
    for body in (b"not JSON", envelope(operation, livemode=True), envelope(operation, livemode=0),
                 envelope(operation, data=None), envelope("malformed")):
        assert api.post(PATH, content=body, headers=signed(body)).status_code == 400
    for body in (envelope(operation, account="acct_elsewhere"), envelope(operation, type="charge.refunded"),
                 envelope(operation).replace(b"ch_fixture", b"ch_other"),
                 envelope(operation).replace(b'"status": "failed"', b'"status": "succeeded"')):
        assert api.post(PATH, content=body, headers=signed(body)).status_code == 204
    with sessions() as db:
        assert db.query(StripeTestEvent).count() == 0


def test_concurrent_redelivery_and_event_id_conflict(inbox):
    api, sessions = inbox
    body = envelope(str(uuid4()), type="refund.updated")
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda age: api.post(PATH, content=body, headers=signed(body, age=age)), range(4)))
    assert [r.status_code for r in responses] == [204] * 4
    conflict = body.replace(b"re_original", b"re_conflict")
    assert api.post(PATH, content=conflict, headers=signed(conflict)).status_code == 409
    with sessions() as db:
        saved = db.query(StripeTestEvent).one()
        assert saved.receipt_id == "re_original" and saved.processed_at is None


def test_failure_probe_requires_a_matching_fresh_receipt_and_only_reads(inbox, monkeypatch):
    api, sessions = inbox
    adapter = StripeTestRefundAdapter("sk_test_fixture", "ch_fixture")
    body = envelope(adapter.failure_probe_operation)
    refund = json.loads(body)["data"]["object"]
    refund["status"] = "succeeded"
    calls = []

    def provider(method, url, **kwargs):
        assert method == "GET"
        calls.append(url)
        if url.endswith("/charges/ch_fixture"):
            return httpx.Response(200, json={
                "object": "charge", "id": "ch_fixture", "livemode": False, "currency": "usd", "paid": True,
                "captured": True, "status": "succeeded", "amount_refunded": 0,
                "payment_method_details": {"type": "card", "card": {"brand": "visa", "last4": "5126"}},
            })
        assert url.endswith("/refunds/re_original")
        return httpx.Response(200, json=refund)

    monkeypatch.setattr(httpx, "request", provider)
    assert api.post(PATH, content=body, headers=signed(body)).status_code == 204
    assert not calls
    with sessions() as db, pytest.raises(DownstreamUnavailable):
        process_event(db, "evt_original", adapter)
    with sessions() as db:
        assert db.get(StripeTestEvent, "evt_original").processed_at is None
    refund["status"] = "failed"
    with sessions() as db:
        assert process_event(db, "evt_original", adapter) == "PROBE_CONFIRMED"
    assert api.post(PATH, content=body, headers=signed(body)).status_code == 204
    with sessions() as db:
        assert process_event(db, "evt_original", adapter) == "PROBE_CONFIRMED"
    assert len(calls) == 4


def test_pending_command_is_local_and_processing_needs_test_credentials(inbox, monkeypatch, capsys):
    import app.process_stripe_events as worker

    api, sessions = inbox
    body = envelope(str(uuid4()))
    assert api.post(PATH, content=body, headers=signed(body)).status_code == 204
    monkeypatch.setattr(worker, "SessionLocal", sessions)
    monkeypatch.delenv("VERITYGRID_STRIPE_TEST_KEY", raising=False)
    monkeypatch.setattr(httpx, "request", lambda *_args, **_kwargs: pytest.fail("Unexpected provider call"))
    assert worker.main(["--pending"]) == 0
    assert capsys.readouterr().out.strip() == "evt_original"
    assert worker.main(["--process", "evt_original"]) == 1
    monkeypatch.setenv("VERITYGRID_OPERATOR_IDENTITIES", "[]")
    assert worker.main(["--pending"]) == 1
