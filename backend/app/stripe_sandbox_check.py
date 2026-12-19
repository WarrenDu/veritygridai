"""Run the dedicated Visa 4242 sandbox experiment from a private terminal."""

import json
import os
from pathlib import Path
import re
import time
from uuid import uuid4

import httpx

from .downstream import DownstreamUnavailable
from .stripe_test_refunds import StripeTestRefundAdapter


def prepare_payment(key: str, folder: Path, *, failure=False):
    if not re.fullmatch(r"(sk|rk)_test_[a-zA-Z0-9]+", key):
        raise ValueError("Use the verified Stripe test-key window.")
    folder.mkdir(parents=True, exist_ok=True)
    state = folder / ("visa5126.json" if failure else "visa4242.json")
    if not state.exists():
        with state.open("x", encoding="utf-8") as file:
            json.dump({"operation": str(uuid4()), "started": int(time.time())}, file)
    data = json.loads(state.read_text(encoding="utf-8"))

    def save():
        temp = state.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        temp.replace(state)

    if "charge" not in data:
        if not 0 <= time.time() - data["started"] < 23 * 3600:
            raise ValueError("Check Stripe for the original payment before proceeding.")
        response = httpx.post(
            "https://api.stripe.com/v1/payment_intents",
            headers={"Authorization": f"Bearer {key}", "Idempotency-Key": data["operation"]},
            data={"amount": "100", "currency": "usd",
                  "payment_method": "pm_card_refundFail" if failure else "pm_card_visa",
                  "confirm": "true", "automatic_payment_methods[enabled]": "true",
                  "automatic_payment_methods[allow_redirects]": "never",
                  "description": "VerityGrid sandbox refund check"},
            trust_env=False, follow_redirects=False, timeout=15,
        )
        if response.status_code != 200:
            raise ValueError(f"Stripe payment HTTP {response.status_code}. Check sandbox request logs.")
        payment = response.json()
        if (payment.get("livemode") is not False or payment.get("status") != "succeeded"
                or payment.get("amount_received") != 100 or payment.get("currency") != "usd"
                or not re.fullmatch(r"ch_[a-zA-Z0-9]+", payment.get("latest_charge") or "")):
            raise ValueError("Payment could not be verified. Check Stripe before proceeding.")
        data["charge"] = payment["latest_charge"]
        save()
        print("Verified $1.00 sandbox payment.")

    return StripeTestRefundAdapter(key, data["charge"]), data, save, state


def run(key: str, folder: Path) -> None:
    adapter, data, save, state = prepare_payment(key, folder)
    submit = "attempted" not in data
    if submit:
        data["attempted"] = int(time.time())
        save()
    aged = bool(data.get("created") and time.time() - data["created"] >= 86400)
    refund = adapter.check_contract(submit=submit, require_aged=aged)
    if data.get("receipt", refund.id) != refund.id:
        raise ValueError("Receipt changed. Review the sandbox charge.")
    check = "idempotency" if submit else "aged_lookup" if aged else "lookup"
    data.update(receipt=refund.id, created=refund.created)
    data[check] = int(time.time())
    save()
    print(f"One-cent refund verified. Passed: {check}.")
    print(f"Private record: {state}")


if __name__ == "__main__":
    try:
        run(os.getenv("VERITYGRID_STRIPE_TEST_KEY", ""), Path.home() / ".veritygrid" / "sandbox")
    except (httpx.HTTPError, OSError, json.JSONDecodeError):
        raise SystemExit("Unable to verify the result. Inspect Stripe and the local record before retrying.") from None
    except (ValueError, DownstreamUnavailable) as error:
        raise SystemExit(str(error)) from None
