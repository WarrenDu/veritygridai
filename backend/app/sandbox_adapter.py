"""Opt-in HTTP adapter for the local synthetic refund sandbox."""

import os
import re
from decimal import Decimal
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .downstream import DownstreamOutcome, DownstreamUnavailable, Idempotency
from .tool_registry import REFUND_V1, OrderID


SANDBOX_PORT = 8765


class SandboxRefund(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    organization_id: str = Field(min_length=1, max_length=36)
    order_id: OrderID
    amount: str = Field(pattern=r"^[0-9]{1,9}(\.[0-9]{1,2})?$")


class SandboxReceipt(SandboxRefund):
    ledger_id: str
    operation_id: str
    status: Literal["SUCCEEDED", "FAILED"]


def sandbox_token() -> str:
    token = os.getenv("VERITYGRID_SANDBOX_TOKEN", "")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", token):
        raise ValueError("VERITYGRID_SANDBOX_TOKEN must contain 64 hexadecimal characters")
    return token


def configured_sandbox() -> "SandboxRefundAdapter | None":
    ledger = os.getenv("VERITYGRID_SANDBOX_LEDGER_ID")
    if ledger is None and "VERITYGRID_SANDBOX_TOKEN" not in os.environ:
        return None
    if os.getenv("VERITYGRID_OPERATOR_IDENTITIES"):
        raise ValueError("The refund sandbox is only available in local demo mode")
    try:
        ledger_id = UUID(ledger or "")
    except ValueError:
        raise ValueError("VERITYGRID_SANDBOX_LEDGER_ID must be the sandbox ledger UUID") from None
    return SandboxRefundAdapter(ledger_id, sandbox_token())


class SandboxRefundAdapter:
    contract = REFUND_V1
    idempotency = Idempotency.HOLD_LIFETIME
    supports_recovery_replay = True

    def __init__(self, ledger_id: UUID, token: str) -> None:
        self._ledger_id = str(ledger_id)
        self.adapter_id = f"local-sandbox:{ledger_id}"
        self._token = token

    def submit(
        self, operation_id: str, organization_id: str, order_id: str, amount: Decimal,
    ) -> DownstreamOutcome | None:
        return self._request("PUT", operation_id, organization_id, json={
            "organization_id": organization_id, "order_id": order_id, "amount": str(amount),
        })

    def lookup(self, operation_id: str, organization_id: str) -> DownstreamOutcome | None:
        return self._request("GET", operation_id, organization_id, params={"organization_id": organization_id})

    def lookup_receipt(self, operation_id: str, organization_id: str, receipt_id: str) -> DownstreamOutcome | None:
        if receipt_id != operation_id:
            return None
        return self.lookup(operation_id, organization_id)

    def _request(
        self, method: str, operation_id: str, organization_id: str, **options,
    ) -> DownstreamOutcome | None:
        url = f"http://127.0.0.1:{SANDBOX_PORT}/ledgers/{self._ledger_id}/refunds/{operation_id}"
        try:
            response = httpx.request(
                method, url, headers={"Authorization": f"Bearer {self._token}"},
                trust_env=False, follow_redirects=False, timeout=3, **options,
            )
            # A transport error, decline-like HTTP error or missing record proves
            # nothing about the outcome. Only a matching receipt is terminal.
            if response.status_code != 200:
                return None
            receipt = SandboxReceipt.model_validate_json(response.content)
        except (httpx.HTTPError, ValidationError):
            raise DownstreamUnavailable("No valid sandbox receipt") from None
        if (receipt.ledger_id != self._ledger_id or receipt.operation_id != operation_id
                or receipt.organization_id != organization_id):
            return None
        # The gateway also checks the reserved order and amount before posting.
        return DownstreamOutcome(
            receipt.status, receipt.order_id, Decimal(receipt.amount),
            "SANDBOX_DECLINED" if receipt.status == "FAILED" else None,
            receipt_id=receipt.operation_id,
        )
