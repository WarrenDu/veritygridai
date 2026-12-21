"""Stripe sandbox contract check for a dedicated demo charge. Never accepts live keys."""

import argparse
import json
import os
import re
import time
from decimal import Decimal
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .downstream import DownstreamOutcome, DownstreamUnavailable, Idempotency
from .tool_registry import REFUND_V1


class StripeRefund(BaseModel):
    model_config = ConfigDict(strict=True)
    object: Literal["refund"]
    id: str = Field(pattern=r"^re_[a-zA-Z0-9]+$")
    charge: str
    currency: Literal["usd"]
    amount: int = Field(gt=0)
    status: str
    metadata: dict[str, str]
    created: int | None = Field(default=None, gt=0)


class _Page(BaseModel):
    model_config = ConfigDict(strict=True)
    object: Literal["list"]
    data: list[StripeRefund]
    has_more: bool


class StripeTestRefundAdapter:
    """One Stripe sandbox charge represents demo-org's ORDER-1024."""

    # Stripe v1 can prune idempotency keys after 24 hours. A hold can last longer.
    contract = REFUND_V1
    idempotency = Idempotency.BOUNDED
    supports_recovery_replay = False

    def __init__(self, key: str, charge: str):
        if not re.fullmatch(r"(sk|rk)_test_[A-Za-z0-9]+", key):
            raise ValueError("Expected a Stripe test secret or restricted test key")
        if not re.fullmatch(r"ch_[a-zA-Z0-9]{1,80}", charge):
            raise ValueError("Expected a Stripe test charge ID")
        self.adapter_id = f"stripe-test:{charge}"
        self._key = key
        self._charge = charge

    def _request(self, method: str, path: str, *, operation_id: str | None = None, **options) -> dict:
        headers = {"Authorization": f"Bearer {self._key}", "Stripe-Version": "2026-11-18.endive"}
        if operation_id is not None:
            headers["Idempotency-Key"] = operation_id
        try:
            response = httpx.request(
                method, f"https://api.stripe.com/v1/{path}", headers=headers,
                trust_env=False, follow_redirects=False, timeout=10, **options,
            )
            if response.status_code != 200:
                raise DownstreamUnavailable(f"Stripe sandbox returned HTTP {response.status_code}")
            data = response.json()
        except (httpx.HTTPError, ValueError, RecursionError):
            raise DownstreamUnavailable("No valid Stripe sandbox response") from None
        if not isinstance(data, dict) or data.get("livemode", False) is not False:
            raise DownstreamUnavailable("Unexpected Stripe sandbox response")
        return data

    def _check_charge(self, *, last4: Literal["4242", "5126"] = "4242") -> int:
        charge = self._request("GET", f"charges/{self._charge}")
        details = charge.get("payment_method_details")
        card = details.get("card") if isinstance(details, dict) and details.get("type") == "card" else None
        # Only the standalone delayed-failure check may select the 5126 fixture.
        if (charge.get("object") != "charge" or charge.get("id") != self._charge
                or charge.get("livemode") is not False or charge.get("currency") != "usd"
                or charge.get("paid") is not True or charge.get("captured") is not True
                or charge.get("status") != "succeeded" or not isinstance(card, dict)
                or card.get("brand") != "visa" or card.get("last4") != last4
                or type(charge.get("amount_refunded")) is not int):
            raise DownstreamUnavailable(f"Expected a captured USD Stripe test Visa charge ending in {last4}")
        return charge["amount_refunded"]

    def _create(self, operation_id: str, cents: int) -> StripeRefund:
        data = self._request("POST", "refunds", operation_id=operation_id, data={
            "charge": self._charge, "amount": str(cents), "metadata[veritygrid_operation]": operation_id,
        })
        try:
            refund = StripeRefund.model_validate(data)
        except ValidationError:
            raise DownstreamUnavailable("Invalid Stripe sandbox refund") from None
        if (refund.charge != self._charge or refund.amount != cents
                or refund.metadata.get("veritygrid_operation") != operation_id):
            raise DownstreamUnavailable("Mismatched Stripe sandbox refund")
        return refund

    def _page(self, params: dict[str, str]) -> _Page:
        try:
            return _Page.model_validate(self._request("GET", "refunds", params=params))
        except ValidationError:
            raise DownstreamUnavailable("Invalid Stripe refund list") from None

    def _find(self, operation_id: str) -> StripeRefund | None:
        params = {"charge": self._charge, "limit": "100"}
        match = None
        # Never settle on an incomplete scan or an ambiguous operation reference.
        for _ in range(10):
            page = self._page(params)
            for refund in page.data:
                if refund.charge != self._charge:
                    return None
                if refund.metadata.get("veritygrid_operation") == operation_id:
                    if match is not None:
                        return None
                    match = refund
            if not page.has_more:
                return match
            if not page.data or params.get("starting_after") == page.data[-1].id:
                return None
            params["starting_after"] = page.data[-1].id
        return None

    @staticmethod
    def _outcome(refund: StripeRefund | None) -> DownstreamOutcome | None:
        if refund is None or refund.status not in ("succeeded", "failed", "canceled"):
            return None
        amount = Decimal(refund.amount) / 100
        if refund.status == "succeeded":
            return DownstreamOutcome("SUCCEEDED", "ORDER-1024", amount, receipt_id=refund.id)
        return DownstreamOutcome("FAILED", "ORDER-1024", amount, f"STRIPE_{refund.status.upper()}", refund.id)

    def submit(
        self, operation_id: str, organization_id: str, order_id: str, amount: Decimal,
    ) -> DownstreamOutcome | None:
        cents = amount * 100
        if (organization_id != "demo-org" or order_id != "ORDER-1024"
                or not cents.is_finite() or cents <= 0 or cents != int(cents)):
            raise DownstreamUnavailable("Refund outside the Stripe test fixture")
        self._check_charge()
        return self._outcome(self._create(operation_id, int(cents)))

    def lookup(self, operation_id: str, organization_id: str) -> DownstreamOutcome | None:
        if organization_id != "demo-org":
            return None
        self._check_charge()
        return self._outcome(self._find(operation_id))

    def lookup_receipt(self, operation_id: str, organization_id: str, receipt_id: str) -> DownstreamOutcome | None:
        """Recheck the original provider object without relying on the idempotency cache."""
        if organization_id != "demo-org":
            return None
        self._check_charge()
        return self._outcome(self._retrieve(operation_id, receipt_id))

    def _retrieve(self, operation_id: str, receipt_id: str) -> StripeRefund | None:
        if not re.fullmatch(r"re_[a-zA-Z0-9]+", receipt_id):
            return None
        try:
            refund = StripeRefund.model_validate(self._request("GET", f"refunds/{receipt_id}"))
        except ValidationError:
            raise DownstreamUnavailable("Invalid Stripe receipt") from None
        if (refund.id != receipt_id or refund.charge != self._charge
                or refund.metadata.get("veritygrid_operation") != operation_id):
            return None
        return refund

    def _require_unused_charge(self, refunded: int) -> None:
        existing = self._page({"charge": self._charge, "limit": "1"})
        if refunded != 0 or existing.data or existing.has_more:
            raise DownstreamUnavailable("Use a fresh test charge or run the read-only lookup")

    @property
    def failure_probe_operation(self) -> str:
        return str(uuid5(NAMESPACE_URL, f"veritygrid/stripe-failure/{self._charge}"))

    def submit_failure_probe(self) -> str:
        self._require_unused_charge(self._check_charge(last4="5126"))
        refund = self._create(self.failure_probe_operation, 1)
        if refund.status != "succeeded":
            raise DownstreamUnavailable("The test refund did not initially succeed")
        return refund.id

    def check_failure_probe(self, receipt_id: str) -> None:
        self._check_charge(last4="5126")
        refund = self._retrieve(self.failure_probe_operation, receipt_id)
        if refund is None or refund.amount != 1 or refund.status != "failed":
            raise DownstreamUnavailable("No matching late failure confirmed. Retry the read-only check later")

    def check_contract(self, *, submit: bool, require_aged: bool = False) -> StripeRefund:
        """Probe one dedicated test charge, or reconcile a prior probe using GET only."""
        if submit and require_aged:
            raise ValueError("The aged-refund check is read-only")
        operation = str(uuid5(NAMESPACE_URL, f"veritygrid/stripe-probe/{self._charge}"))
        refunded = self._check_charge()
        first = None
        if submit:
            self._require_unused_charge(refunded)
            first = self._create(operation, 1)
            if first.status != "succeeded":
                raise DownstreamUnavailable("Unexpected probe status. Use read-only lookup")
            repeated = self._create(operation, 1)
            if repeated.id != first.id or repeated.status != first.status:
                raise DownstreamUnavailable("Stripe did not return the original refund")
        found = self._find(operation)
        if (found is None or found.status != "succeeded" or found.amount != 1
                or (first is not None and found.id != first.id) or self._check_charge() != 1):
            raise DownstreamUnavailable("Could not reconcile exactly one test cent")
        if require_aged and (found.created is None or time.time() - found.created < 24 * 3600):
            raise DownstreamUnavailable("The matching refund must be at least 24 hours old")
        return found


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--submit-test-cent", action="store_true", help="Submit the same one-cent test refund twice")
    mode.add_argument("--check-aged", action="store_true", help="Look up a test refund at least 24 hours old")
    mode.add_argument("--submit-failure-cent", action="store_true", help="Start a delayed failure on test Visa 5126")
    mode.add_argument("--check-failure", metavar="REFUND_ID", help="Read the original delayed-failure receipt")
    parser.add_argument("--json", action="store_true", help="Print a JSON record on success")
    args = parser.parse_args(argv)
    try:
        adapter = StripeTestRefundAdapter(
            os.getenv("VERITYGRID_STRIPE_TEST_KEY", ""), os.getenv("VERITYGRID_STRIPE_TEST_CHARGE", ""),
        )
        if args.submit_failure_cent:
            receipt_id = adapter.submit_failure_probe()
            check = "initial_failure_probe_submission"
            message = f"Initial test refund succeeded. Run --check-failure {receipt_id} in a few minutes."
        elif args.check_failure is not None:
            adapter.check_failure_probe(args.check_failure)
            receipt_id = args.check_failure
            check = "delayed_failure_lookup"
            message = "The original one-cent test refund now reports failure."
        else:
            refund = adapter.check_contract(submit=args.submit_test_cent, require_aged=args.check_aged)
            receipt_id = refund.id
            check = "idempotency" if args.submit_test_cent else "aged_lookup" if args.check_aged else "lookup"
            message = "Idempotency and reconciliation passed." if args.submit_test_cent else "One test cent reconciled."
    except (ValueError, DownstreamUnavailable) as error:
        raise SystemExit(str(error)) from None
    if args.json:
        print(json.dumps({
            "provider": "stripe_test", "check": check, "result": "passed",
            "checked_at_unix": int(time.time()), "refund_id": receipt_id,
            "amount_cents": 1, "currency": "usd",
        }))
    else:
        print(message)


if __name__ == "__main__":
    main()
