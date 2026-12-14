"""Contract for idempotent refund adapters and authoritative outcome lookup."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol


class DownstreamUnavailable(Exception):
    """The adapter cannot determine whether the refund completed."""


@dataclass(frozen=True)
class DownstreamOutcome:
    status: Literal["SUCCEEDED", "FAILED"]
    order_id: str
    amount: Decimal
    reason: str | None = None
    receipt_id: str | None = None


class RefundAdapter(Protocol):
    """Adapters may set supports_recovery_replay = True if submit deduplicates
    concurrent and repeated operation IDs for the full lifetime of any hold.
    """

    # Keep this ID stable across restarts and distinct for each downstream account.
    adapter_id: str

    def submit(
        self, operation_id: str, organization_id: str, order_id: str, amount: Decimal,
    ) -> DownstreamOutcome | None:
        """Use operation_id as the downstream idempotency key."""
        ...

    def lookup(self, operation_id: str, organization_id: str) -> DownstreamOutcome | None:
        """Return an authoritative terminal outcome, or None if still unresolved."""
        ...


@dataclass(frozen=True)
class DownstreamAttempt:
    operation_id: str
    organization_id: str
    idempotency_key: str
    action_hash: str
    agent_id: str
    adapter_id: str
    order_id: str
    amount: Decimal
    submit: bool
