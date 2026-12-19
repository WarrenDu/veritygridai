"""Run the dedicated Visa 4242 sandbox experiment from a private terminal."""

import argparse
from datetime import datetime, timezone
from getpass import GetPassWarning, getpass
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import time
from uuid import uuid4
import warnings

import httpx

from .downstream import DownstreamUnavailable
from .stripe_test_refunds import StripeTestRefundAdapter


DAY = 24 * 60 * 60


def save_record(state: Path, data: dict, *, original: bytes | None = None) -> None:
    temp = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=state.parent, delete=False) as file:
            temp = Path(file.name)
            json.dump(data, file, indent=2)
            file.flush()
            os.fsync(file.fileno())
        if original is not None and state.read_bytes() != original:
            raise ValueError("Private record changed during verification. Retry the read-only check.")
        temp.replace(state)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def read_record(state: Path) -> tuple[bytes, dict]:
    if not state.is_file():
        raise ValueError("Original visa4242.json missing. Restore the original record before checking.")
    original = state.read_bytes()
    data = json.loads(original)
    if not isinstance(data, dict):
        raise ValueError("Invalid payment record. Restore the original record.")
    return original, data


def eligible_at(data: dict) -> int:
    if (not isinstance(data.get("receipt"), str)
            or not re.fullmatch(r"re_[a-zA-Z0-9]+", data["receipt"])
            or not isinstance(data.get("charge"), str)
            or not re.fullmatch(r"ch_[a-zA-Z0-9]{1,80}", data["charge"])
            or type(data.get("created")) is not int or not 0 < data["created"] <= time.time()):
        raise ValueError("Missing or invalid original charge, receipt or creation time.")
    return data["created"] + DAY


def show_status(folder: Path) -> None:
    """Read local evidence without asking for a key or contacting Stripe."""
    _, data = read_record(folder / "visa4242.json")
    due = eligible_at(data)
    now = time.time()
    checked = data.get("aged_lookup")
    if type(checked) is int and due <= checked <= now:
        print("Aged lookup recorded at", datetime.fromtimestamp(checked, timezone.utc).astimezone().isoformat())
    elif now < due:
        print("Eligible at", datetime.fromtimestamp(due, timezone.utc).astimezone().isoformat())
    else:
        print("Eligible now. Run with --check-aged to verify the original refund.")
    print("Local record only. No Stripe request made.")


def check_aged(key: str, folder: Path) -> None:
    """Only verify a previously recorded refund. Never initialize a payment."""
    state = folder / "visa4242.json"
    verify_saved(key, state, *read_record(state), require_aged=True)


def verify_saved(key: str, state: Path, original: bytes, data: dict, *, require_aged: bool) -> None:
    due = eligible_at(data)
    aged = time.time() >= due
    if require_aged and not aged:
        when = datetime.fromtimestamp(due, timezone.utc).astimezone()
        raise ValueError(f"Too early. Retry at {when.isoformat()} or later. No Stripe request made.")
    if not key:
        if not sys.stdin.isatty():
            raise ValueError("Run in a private terminal or set VERITYGRID_STRIPE_TEST_KEY locally.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            try:
                key = getpass("Stripe sandbox key (hidden): ").strip()
            except GetPassWarning:
                raise ValueError("Cannot hide input. Use a private terminal with hidden input support.") from None
    adapter = StripeTestRefundAdapter(key, data["charge"])
    refund = adapter.check_contract(submit=False, require_aged=aged)
    if refund.id != data["receipt"] or refund.created != data["created"]:
        raise ValueError("Stripe receipt or creation time differs from the original record.")
    now = int(time.time())
    if aged:
        previous = data.get("aged_lookup")
        if type(previous) is not int or not due <= previous <= now:
            data["aged_lookup"] = now
    else:
        data["lookup"] = now
    save_record(state, data, original=original)
    print("Passed: aged_lookup. Original one-cent refund verified after 24 hours." if aged
          else "One-cent refund verified. Passed: lookup.")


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
        save_record(state, data)

    if "charge" not in data:
        if "attempted" in data:
            raise ValueError("Missing original charge after a refund attempt. Restore the original record.")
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
    state = folder / "visa4242.json"
    if state.is_file():
        original, data = read_record(state)
        if {"receipt", "created", "idempotency", "lookup", "aged_lookup"} & data.keys():
            return verify_saved(key, state, original, data, require_aged=False)
    adapter, data, save, state = prepare_payment(key, folder)
    submit = "attempted" not in data
    if submit:
        data["attempted"] = int(time.time())
        save()
    refund = adapter.check_contract(submit=submit)
    if refund.created is None or refund.created > time.time():
        raise DownstreamUnavailable("Missing or future Stripe refund timestamp. Retry the lookup later.")
    check = "idempotency" if submit else "lookup"
    data.update(receipt=refund.id, created=refund.created)
    data[check] = int(time.time())
    save()
    print(f"One-cent refund verified. Passed: {check}.")
    print(f"Private record: {state}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check-aged", action="store_true", help="Verify the original 4242 record using GET only")
    modes.add_argument("--status", action="store_true", help="Check local eligibility without contacting Stripe")
    args = parser.parse_args(argv)
    folder = Path.home() / ".veritygrid" / "sandbox"
    try:
        if args.status:
            return show_status(folder)
        command = check_aged if args.check_aged else run
        command(os.getenv("VERITYGRID_STRIPE_TEST_KEY", ""), folder)
    except (httpx.HTTPError, OSError, EOFError, json.JSONDecodeError):
        raise SystemExit("Unable to verify the result. Inspect Stripe and the local record before retrying.") from None
    except (ValueError, DownstreamUnavailable) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
