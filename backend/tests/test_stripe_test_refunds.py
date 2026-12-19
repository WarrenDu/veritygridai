import json
from decimal import Decimal

import httpx
import pytest

from app import stripe_sandbox_check as sandbox
from app.downstream import DownstreamUnavailable
from app.stripe_sandbox_check import check_aged
from app.stripe_test_refunds import StripeTestRefundAdapter, main


CHARGE = {
    "id": "ch_fixture", "object": "charge", "livemode": False, "currency": "usd", "amount_refunded": 0,
    "paid": True, "captured": True, "status": "succeeded",
    "payment_method_details": {"type": "card", "card": {"brand": "visa", "last4": "4242"}},
}
REFUND = {
    "id": "re_fixture", "object": "refund", "charge": "ch_fixture", "amount": 1234,
    "currency": "usd", "status": "succeeded", "metadata": {"veritygrid_operation": "operation"},
}


def page(*refunds, more=False):
    return {"object": "list", "data": list(refunds), "has_more": more}


@pytest.fixture
def stripe(monkeypatch):
    requests = []
    replies = []

    def request(method, url, *, headers, trust_env, follow_redirects, timeout, **options):
        assert not trust_env and not follow_redirects and timeout > 0
        assert url.startswith("https://api.stripe.com/v1/")
        assert headers["Authorization"] == "Bearer sk_test_fixture"
        assert ("Idempotency-Key" in headers) == (method == "POST")
        requests.append((method, url.split("/v1/")[1], headers.copy(), dict(options.get("params", {}))))
        reply = replies.pop(0)
        if callable(reply):
            reply = reply(headers, options)
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    monkeypatch.setattr(httpx, "request", request)
    return StripeTestRefundAdapter("sk_test_fixture", "ch_fixture"), requests, replies


@pytest.mark.parametrize("key", ["", "sk_live_fixture", "rk_live_fixture", "pk_test_fixture", "sk_test_x\n"])
def test_invalid_or_live_credentials_are_rejected(key):
    with pytest.raises(ValueError):
        StripeTestRefundAdapter(key, "ch_fixture")


def test_charge_and_tenant_are_host_bound(stripe):
    adapter, requests, _ = stripe
    with pytest.raises(ValueError):
        StripeTestRefundAdapter("sk_test_fixture", "ch_x/other")
    for org, order, amount in [
        ("other", "ORDER-1024", "1.00"), ("demo-org", "ORDER-2000", "1.00"),
        ("demo-org", "ORDER-1024", "0.001"), ("demo-org", "ORDER-1024", "0"),
    ]:
        with pytest.raises(DownstreamUnavailable):
            adapter.submit("operation", org, order, Decimal(amount))
    assert adapter.lookup("operation", "other") is None
    assert not requests


@pytest.mark.parametrize("invalid", [
    {"livemode": True}, {"livemode": None}, {"id": "ch_other"}, {"currency": "eur"}, {"captured": False},
    {"payment_method_details": {"type": "card", "card": {"brand": "visa", "last4": "5126"}}},
])
def test_preflight_rejects_unexpected_charges_before_submit(stripe, invalid):
    adapter, requests, replies = stripe
    replies.append({**CHARGE, **invalid})
    with pytest.raises(DownstreamUnavailable):
        adapter.submit("operation", "demo-org", "ORDER-1024", Decimal("12.34"))
    assert [method for method, *_ in requests] == ["GET"]


def test_submission_sends_only_test_charge_cents_and_operation(stripe):
    adapter, requests, replies = stripe

    def refund(headers, options):
        assert headers["Idempotency-Key"] == "operation"
        assert options["data"] == {
            "charge": "ch_fixture", "amount": "1234", "metadata[veritygrid_operation]": "operation",
        }
        return REFUND

    replies.extend([CHARGE, refund])
    result = adapter.submit("operation", "demo-org", "ORDER-1024", Decimal("12.34"))
    assert result.status == "SUCCEEDED" and result.amount == Decimal("12.34")
    assert [(method, path) for method, path, *_ in requests] == [("GET", "charges/ch_fixture"), ("POST", "refunds")]


@pytest.mark.parametrize("response", [
    httpx.Response(500, text="private detail"), httpx.Response(200, content=b"{"),
    {**REFUND, "currency": "eur"}, {**REFUND, "metadata": {}}, {**REFUND, "amount": 1235},
    {**REFUND, "amount": True}, {**REFUND, "charge": "ch_other"},
])
def test_invalid_responses_do_not_confirm_or_automatically_retry(stripe, response):
    adapter, requests, replies = stripe
    replies.extend([CHARGE, response])
    with pytest.raises(DownstreamUnavailable) as error:
        adapter.submit("operation", "demo-org", "ORDER-1024", Decimal("12.34"))
    assert "private detail" not in str(error.value)
    assert len(requests) == 2


@pytest.mark.parametrize("status, expected", [
    ("pending", None), ("requires_action", None), ("unknown", None),
    ("failed", "FAILED"), ("canceled", "FAILED"), ("succeeded", "SUCCEEDED"),
])
def test_lookup_scans_all_pages_and_preserves_uncertainty(stripe, status, expected):
    adapter, requests, replies = stripe
    other = {**REFUND, "id": "re_other", "metadata": {}}
    replies.extend([CHARGE, page(other, more=True), page({**REFUND, "status": status})])
    outcome = adapter.lookup("operation", "demo-org")
    assert (outcome.status if outcome else None) == expected
    assert all(method == "GET" for method, *_ in requests)
    assert requests[-1][3] == {"charge": "ch_fixture", "limit": "100", "starting_after": "re_other"}


def test_ambiguous_or_incomplete_scan_cannot_settle(stripe):
    adapter, _, replies = stripe
    for last in (page({**REFUND, "id": "re_other"}), page(more=True), page(REFUND, more=True)):
        replies.extend([CHARGE, page(REFUND, more=True), last])
        assert adapter.lookup("operation", "demo-org") is None


def test_receipt_lookup_rejects_cross_binding_and_uses_only_get(stripe):
    adapter, requests, replies = stripe
    assert adapter.lookup_receipt("operation", "other", "re_fixture") is None
    assert not requests
    for changes in ({"id": "re_other"}, {"charge": "ch_other"}, {"metadata": {}}, {"status": "pending"}):
        replies.extend([CHARGE, {**REFUND, **changes}])
        assert adapter.lookup_receipt("operation", "demo-org", "re_fixture") is None
    replies.extend([CHARGE, {**REFUND, "status": "failed"}])
    outcome = adapter.lookup_receipt("operation", "demo-org", "re_fixture")
    assert outcome.receipt_id == "re_fixture" and outcome.status == "FAILED"
    assert all(method == "GET" and path in ("charges/ch_fixture", "refunds/re_fixture")
               for method, path, *_ in requests)


@pytest.fixture
def probe_env(monkeypatch):
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_KEY", "sk_test_fixture")
    monkeypatch.setenv("VERITYGRID_STRIPE_TEST_CHARGE", "ch_fixture")


def test_delayed_failure_probe_requires_original_one_cent_receipt(stripe, probe_env, capsys):
    adapter, requests, replies = stripe
    fixture = {**CHARGE, "payment_method_details": {"type": "card", "card": {"brand": "visa", "last4": "5126"}}}
    original = {}

    def create(headers, options):
        assert options["data"]["amount"] == "1"
        original.update({**REFUND, "amount": 1, "metadata": {"veritygrid_operation": headers["Idempotency-Key"]}})
        return original

    replies.extend([CHARGE])
    with pytest.raises(DownstreamUnavailable, match="5126"):
        adapter.submit_failure_probe()
    replies.extend([fixture, page(), create])
    main(["--submit-failure-cent", "--json"])
    record = json.loads(capsys.readouterr().out)
    assert record["check"] == "initial_failure_probe_submission"
    receipt = record["refund_id"]
    assert receipt == "re_fixture"
    for changes in ({}, {"status": "failed", "amount": 2}, {"status": "failed", "id": "re_other"}):
        replies.extend([fixture, {**original, **changes}])
        with pytest.raises(DownstreamUnavailable, match="No matching"):
            adapter.check_failure_probe(receipt)
    replies.extend([fixture, {**original, "status": "failed"}])
    main(["--check-failure", receipt, "--json"])
    assert json.loads(capsys.readouterr().out)["check"] == "delayed_failure_lookup"
    assert sum(method == "POST" for method, *_ in requests) == 1


def test_aged_refund_check_requires_provider_timestamp_and_never_posts(stripe, monkeypatch, probe_env, capsys):
    from uuid import NAMESPACE_URL, uuid5
    import app.stripe_test_refunds as stripe_module

    adapter, requests, replies = stripe
    operation = str(uuid5(NAMESPACE_URL, "veritygrid/stripe-probe/ch_fixture"))
    charged = {**CHARGE, "amount_refunded": 1}
    refund = {**REFUND, "amount": 1, "metadata": {"veritygrid_operation": operation}}
    now = 1800000000
    monkeypatch.setattr(stripe_module.time, "time", lambda: now)
    with pytest.raises(ValueError, match="read-only"):
        adapter.check_contract(submit=True, require_aged=True)
    for timestamp in (None, now - 86399, now + 1):
        replies.extend([charged, page({**refund, "created": timestamp}), charged])
        with pytest.raises(DownstreamUnavailable, match="24 hours"):
            adapter.check_contract(submit=False, require_aged=True)
    replies.extend([charged, page({**refund, "created": now - 86400}), charged])
    main(["--check-aged", "--json"])
    assert json.loads(capsys.readouterr().out)["check"] == "aged_lookup"
    assert all(method == "GET" for method, *_ in requests)


def test_saved_aged_check_never_initializes_a_payment(stripe, monkeypatch, tmp_path):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("Unexpected payment"))
    _, requests, _ = stripe
    path = tmp_path / "visa4242.json"
    with pytest.raises(ValueError, match="missing"):
        check_aged("", tmp_path)
    assert not path.exists()
    monkeypatch.setattr("time.time", lambda: 1800000000)
    for data in ({}, {"charge": "ch_fixture", "receipt": "re_fixture", "created": 1800000000 - 86399}):
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError, match="invalid original|Too early"):
            check_aged("", tmp_path)
        assert json.loads(path.read_text()) == data
    assert not requests


@pytest.mark.parametrize("change", [{}, {"id": "re_other"}, {"created": 1800000000 - 86401}])
def test_saved_aged_check_binds_original_receipt(stripe, monkeypatch, tmp_path, change):
    from uuid import NAMESPACE_URL, uuid5

    _, requests, replies = stripe
    monkeypatch.setattr("time.time", lambda: 1800000000)
    original = {"charge": "ch_fixture", "receipt": "re_fixture", "created": 1800000000 - 86400,
                "idempotency": 1800000000 - 86399}
    path = tmp_path / "visa4242.json"
    path.write_text(json.dumps(original))
    operation = str(uuid5(NAMESPACE_URL, "veritygrid/stripe-probe/ch_fixture"))
    charged = {**CHARGE, "amount_refunded": 1}
    refund = {**REFUND, "amount": 1, "metadata": {"veritygrid_operation": operation},
              "created": original["created"], **change}
    replies.extend([charged, page(refund), charged])
    if change:
        with pytest.raises(ValueError, match="differs"):
            check_aged("sk_test_fixture", tmp_path)
        assert json.loads(path.read_text()) == original
    else:
        check_aged("sk_test_fixture", tmp_path)
        assert json.loads(path.read_text()) == {**original, "aged_lookup": 1800000000}
    assert len(requests) == 3 and all(method == "GET" for method, *_ in requests)


@pytest.fixture
def saved_probe(tmp_path, monkeypatch):
    from uuid import NAMESPACE_URL, uuid5

    monkeypatch.setattr(sandbox.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("VERITYGRID_STRIPE_TEST_KEY", raising=False)
    monkeypatch.setattr(sandbox, "getpass", lambda *_: pytest.fail("Unexpected key prompt"))
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("Unexpected payment"))
    monkeypatch.setattr("time.time", lambda: 1800000000)
    path = tmp_path / ".veritygrid" / "sandbox" / "visa4242.json"
    path.parent.mkdir(parents=True)
    original = {"charge": "ch_fixture", "receipt": "re_fixture", "created": 1800000000 - 86400}
    path.write_text(json.dumps(original))
    operation = str(uuid5(NAMESPACE_URL, "veritygrid/stripe-probe/ch_fixture"))
    refund = {**REFUND, "amount": 1, "metadata": {"veritygrid_operation": operation}, "created": original["created"]}
    return path, {**CHARGE, "amount_refunded": 1}, refund


def test_status_is_local_and_does_not_reveal_receipt_or_prompt(saved_probe, stripe, monkeypatch, capsys):
    path, _, _ = saved_probe
    _, requests, _ = stripe
    before = path.read_bytes()
    monkeypatch.setattr("time.time", lambda: 1799999999)
    sandbox.main(["--status"])
    assert "Eligible at" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="Too early"):
        sandbox.main(["--check-aged"])
    monkeypatch.setattr("time.time", lambda: 1800000000)
    sandbox.main(["--status"])
    output = capsys.readouterr().out
    assert "Eligible now" in output and "fixture" not in output
    assert path.read_bytes() == before and not requests


def test_private_prompt_and_aged_repeat_preserve_first_verified_time(saved_probe, stripe, monkeypatch, capsys):
    path, charged, refund = saved_probe
    _, requests, replies = stripe
    monkeypatch.setattr(sandbox.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sandbox, "getpass", lambda prompt: "sk_test_fixture")
    replies.extend([charged, page(refund), charged] * 2)
    sandbox.main(["--check-aged"])
    monkeypatch.setattr("time.time", lambda: 1800000100)
    sandbox.main([])
    sandbox.main(["--status"])
    output = capsys.readouterr().out
    assert "Aged lookup recorded" in output and "fixture" not in output
    assert json.loads(path.read_text())["aged_lookup"] == 1800000000
    assert len(requests) == 6 and all(method == "GET" for method, *_ in requests)


@pytest.mark.parametrize("age", [3600, 86400])
def test_default_repeat_cannot_replace_the_original_timestamp(saved_probe, stripe, monkeypatch, age):
    path, charged, refund = saved_probe
    _, requests, replies = stripe
    before = path.read_bytes()
    monkeypatch.setattr("time.time", lambda: refund["created"] + age)
    replies.extend([charged, page({**refund, "created": refund["created"] - 1}), charged])
    with pytest.raises(ValueError, match="differs"):
        sandbox.run("sk_test_fixture", path.parent)
    assert path.read_bytes() == before and all(method == "GET" for method, *_ in requests)


def test_aged_lookup_preserves_record_on_provider_error_or_concurrent_change(saved_probe, stripe):
    path, charged, refund = saved_probe
    _, requests, replies = stripe
    before = path.read_bytes()
    replies.append(httpx.Response(503))
    with pytest.raises(DownstreamUnavailable, match="503"):
        check_aged("sk_test_fixture", path.parent)
    assert path.read_bytes() == before

    def concurrent_update(headers, options):
        path.write_bytes(before + b"\n")
        return page(refund)

    replies.extend([charged, concurrent_update, charged])
    with pytest.raises(ValueError, match="changed during verification"):
        check_aged("sk_test_fixture", path.parent)
    assert path.read_bytes() == before + b"\n"
    assert list(path.parent.iterdir()) == [path]
    assert all(method == "GET" for method, *_ in requests)


def test_key_prompt_stops_before_echo_fallback(saved_probe, stripe, monkeypatch):
    import warnings

    def unsafe_prompt(prompt):
        warnings.warn("Cannot hide input", sandbox.GetPassWarning)
        pytest.fail("Should stop before reading visible input")

    monkeypatch.setattr(sandbox.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sandbox, "getpass", unsafe_prompt)
    with pytest.raises(SystemExit, match="Cannot hide input"):
        sandbox.main(["--check-aged"])
    assert not stripe[1]


def test_interrupted_refund_recovers_with_reads_only(saved_probe, stripe):
    path, charged, refund = saved_probe
    _, requests, replies = stripe
    pending = {"charge": "ch_fixture", "attempted": refund["created"]}
    path.write_text(json.dumps(pending))
    replies.extend([charged, page(refund), charged])
    sandbox.run("sk_test_fixture", path.parent)
    assert json.loads(path.read_text()) == {
        **pending, "receipt": refund["id"], "created": refund["created"], "lookup": 1800000000,
    }
    assert [method for method, *_ in requests] == ["GET"] * 3


@pytest.mark.parametrize("created", [None, 1800000001])
def test_interrupted_lookup_requires_a_valid_provider_time(saved_probe, stripe, created):
    path, charged, refund = saved_probe
    _, requests, replies = stripe
    pending = {"charge": "ch_fixture", "attempted": refund["created"]}
    path.write_text(json.dumps(pending))
    replies.extend([charged, page({**refund, "created": created}), charged])
    with pytest.raises(DownstreamUnavailable, match="timestamp"):
        sandbox.run("sk_test_fixture", path.parent)
    assert json.loads(path.read_text()) == pending
    assert all(method == "GET" for method, *_ in requests)


def test_incomplete_original_never_starts_payment_or_refund(saved_probe, stripe):
    path, _, _ = saved_probe
    for field in ("charge", "receipt", "created"):
        data = {"charge": "ch_fixture", "receipt": "re_fixture", "created": 1799913600}
        del data[field]
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError, match="invalid original"):
            sandbox.run("sk_test_fixture", path.parent)
        assert json.loads(path.read_text()) == data
    path.write_text(json.dumps({"attempted": 1799913600}))
    with pytest.raises(ValueError, match="Missing original charge"):
        sandbox.run("sk_test_fixture", path.parent)
    assert not stripe[1]


def test_contract_probe_checks_one_cent_and_can_reconcile_without_post(stripe, probe_env, capsys):
    _, requests, replies = stripe
    created = []

    def create(headers, options):
        operation = headers["Idempotency-Key"]
        assert options["data"]["amount"] == "1"
        assert options["data"]["metadata[veritygrid_operation]"] == operation
        created.append({**REFUND, "amount": 1, "metadata": {"veritygrid_operation": operation}})
        return created[-1]

    charged = {**CHARGE, "amount_refunded": 1}
    replies.extend([CHARGE, page(), create, create, lambda *_: page(created[0]), charged])
    main(["--submit-test-cent", "--json"])
    record = json.loads(capsys.readouterr().out)
    assert isinstance(record.pop("checked_at_unix"), int)
    assert record == {
        "provider": "stripe_test", "check": "idempotency", "result": "passed",
        "refund_id": "re_fixture", "amount_cents": 1, "currency": "usd",
    }
    assert len(created) == 2 and created[0] == created[1]
    requests.clear()
    replies.extend([charged, page(created[0]), charged])
    main(["--json"])
    assert json.loads(capsys.readouterr().out)["check"] == "lookup"
    assert all(method == "GET" for method, *_ in requests)
    replies.extend([CHARGE, page({**REFUND, "status": "pending"})])
    with pytest.raises(SystemExit, match="fresh"):
        main(["--submit-test-cent", "--json"])
    assert capsys.readouterr().out == ""
    assert all(method == "GET" for method, *_ in requests)


@pytest.mark.parametrize("problem, message", [
    ("duplicate", "original refund"), ("wrong_total", "exactly one test cent"), ("lost_response", "No valid"),
])
def test_contract_probe_does_not_report_unverified_idempotency(stripe, problem, message):
    adapter, requests, replies = stripe
    created = {}

    def first(headers, options):
        created.update({**REFUND, "amount": 1, "metadata": {"veritygrid_operation": headers["Idempotency-Key"]}})
        return created

    def repeat(headers, options):
        if problem == "lost_response":
            raise httpx.ReadTimeout("lost")
        return {**created, "id": "re_duplicate"} if problem == "duplicate" else created

    replies.extend([CHARGE, page(), first, repeat, lambda *_: page(created), {**CHARGE, "amount_refunded": 2}])
    with pytest.raises(DownstreamUnavailable, match=message):
        adapter.check_contract(submit=True)
    assert sum(method == "POST" for method, *_ in requests) == 2
