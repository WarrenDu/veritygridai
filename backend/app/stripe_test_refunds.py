"""Stripe sandbox contract check for a dedicated demo charge. Never accepts live keys."""

import argparse
import os
import re
from decimal import Decimal
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .downstream import DownstreamOutcome, DownstreamUnavailable


class _Refund(BaseModel):
    model_config = ConfigDict(strict=True)
    object: Literal["refund"]
    id: str = Field(pattern=r"^re_[a-zA-Z0-9]+$")
    charge: str
    currency: Literal["usd"]
    amount: int = Field(gt=0)
    status: str
    metadata: dict[str, str]


class _Page(BaseModel):
    model_config = ConfigDict(strict=True)
    object: Literal["list"]
    data: list[_Refund]
    has_more: bool


class StripeTestRefundAdapter:
    """One Stripe sandbox charge represents demo-org's ORDER-1024."""

    # Stripe v1 can prune idempotency keys after 24 hours. A hold can last longer.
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

    def _check_charge(self) -> int:
        charge = self._request("GET", f"charges/{self._charge}")
        details = charge.get("payment_method_details")
        card = details.get("card") if isinstance(details, dict) and details.get("type") == "card" else None
        # Exclude Stripe's asynchronous refund fixtures, including late failures.
        if (charge.get("object") != "charge" or charge.get("id") != self._charge
                or charge.get("livemode") is not False or charge.get("currency") != "usd"
                or charge.get("paid") is not True or charge.get("captured") is not True
                or charge.get("status") != "succeeded" or not isinstance(card, dict)
                or card.get("brand") != "visa" or card.get("last4") != "4242"
                or type(charge.get("amount_refunded")) is not int):
            raise DownstreamUnavailable("Expected a captured USD Stripe test Visa charge ending in 4242")
        return charge["amount_refunded"]

    def _create(self, operation_id: str, cents: int) -> _Refund:
        data = self._request("POST", "refunds", operation_id=operation_id, data={
            "charge": self._charge, "amount": str(cents), "metadata[veritygrid_operation]": operation_id,
        })
        try:
            refund = _Refund.model_validate(data)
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

    def _find(self, operation_id: str) -> _Refund | None:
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
    def _outcome(refund: _Refund | None) -> DownstreamOutcome | None:
        if refund is None or refund.status not in ("succeeded", "failed", "canceled"):
            return None
        amount = Decimal(refund.amount) / 100
        if refund.status == "succeeded":
            return DownstreamOutcome("SUCCEEDED", "ORDER-1024", amount)
        return DownstreamOutcome("FAILED", "ORDER-1024", amount, f"STRIPE_{refund.status.upper()}")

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

    def check_contract(self, *, submit: bool) -> None:
        """Probe one dedicated test charge, or reconcile a prior probe using GET only."""
        operation = str(uuid5(NAMESPACE_URL, f"veritygrid/stripe-probe/{self._charge}"))
        refunded = self._check_charge()
        first = None
        if submit:
            existing = self._page({"charge": self._charge, "limit": "1"})
            if refunded != 0 or existing.data or existing.has_more:
                raise DownstreamUnavailable("Use a fresh test charge or run the read-only lookup")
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--submit-test-cent", action="store_true", help="Submit the same one-cent test refund twice")
    args = parser.parse_args()
    try:
        adapter = StripeTestRefundAdapter(
            os.getenv("VERITYGRID_STRIPE_TEST_KEY", ""), os.getenv("VERITYGRID_STRIPE_TEST_CHARGE", ""),
        )
        adapter.check_contract(submit=args.submit_test_cent)
    except (ValueError, DownstreamUnavailable) as error:
        raise SystemExit(str(error)) from None
    print("One test cent reconciled." if not args.submit_test_cent else "Idempotency and reconciliation passed.")
