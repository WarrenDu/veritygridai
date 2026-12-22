from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType


class OrderStatus(StrEnum):
    PROCESSING = "processing"
    SHIPPED = "shipped"


class SyntheticOrderStatus:
    """Local fixture only. No shared refund catalog or caller-supplied data source."""

    _statuses = MappingProxyType({
        ("demo-org", "ORDER-1024"): OrderStatus.SHIPPED,
        ("demo-org", "ORDER-2000"): OrderStatus.PROCESSING,
    })

    def lookup(self, organization_id: str, order_id: str) -> OrderStatus | None:
        return self._statuses.get((organization_id, order_id))


class SyntheticRefundEnvironment:
    """Synthetic order catalog. The gateway commits successful refunds to its ledger."""

    def __init__(self) -> None:
        self.orders = {
            "ORDER-1024": {"customer_id": "CUSTOMER-1", "value": Decimal("250.00"), "eligible": True},
            "ORDER-2000": {"customer_id": "CUSTOMER-2", "value": Decimal("25.00"), "eligible": True},
        }

    def execute_refund(self, order_id: str, amount: str, order_total: Decimal) -> dict:
        order = self.orders.get(order_id)
        if not order:
            return {"status": "FAILED", "reason": "ORDER_NOT_FOUND"}
        refund_amount = Decimal(amount)
        if not order["eligible"]:
            return {"status": "FAILED", "reason": "ORDER_NOT_ELIGIBLE"}
        if order_total + refund_amount > order["value"]:
            return {"status": "FAILED", "reason": "AMOUNT_EXCEEDS_ORDER_VALUE"}
        return {
            "status": "SUCCEEDED",
            "order_id": order_id,
            "amount": str(refund_amount),
        }
