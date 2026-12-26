"""Contract for idempotent refund adapters and authoritative outcome lookup."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
import re
from typing import Literal, Protocol

from .tool_registry import REFUND_V1, ToolContract


class Idempotency(Enum):
    """How long the service deduplicates the same downstream operation ID."""

    BOUNDED = "bounded"
    HOLD_LIFETIME = "hold_lifetime"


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
    contract: ToolContract
    idempotency: Idempotency
    supports_recovery_replay: bool

    def submit(
        self, operation_id: str, organization_id: str, order_id: str, amount: Decimal,
    ) -> DownstreamOutcome | None:
        """Use operation_id as the downstream idempotency key."""
        ...

    def lookup(self, operation_id: str, organization_id: str) -> DownstreamOutcome | None:
        """Return an authoritative terminal outcome, or None if still unresolved."""
        ...


def can_submit(adapter: RefundAdapter, contract: ToolContract, *, replay: bool) -> bool:
    """Validate server configuration before reserving funds and again before I/O."""
    identifier = getattr(adapter, "adapter_id", None)
    retention = getattr(adapter, "idempotency", None)
    opted_in = getattr(adapter, "supports_recovery_replay", None)
    return (
        contract is REFUND_V1 and getattr(adapter, "contract", None) is contract
        and isinstance(identifier, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", identifier) is not None
        and callable(getattr(adapter, "submit", None)) and callable(getattr(adapter, "lookup", None))
        and isinstance(retention, Idempotency) and type(opted_in) is bool
        and (not opted_in or retention is Idempotency.HOLD_LIFETIME)
        and (not replay or opted_in)
    )


Operation = Literal["submit", "replay", "lookup"]


@dataclass(frozen=True)
class DownstreamAttempt:
    operation_id: str
    decision_id: str
    reserved_at: datetime
    organization_id: str
    idempotency_key: str
    action_hash: str
    agent_id: str
    adapter_id: str
    order_id: str
    amount: Decimal
    operation: Operation
