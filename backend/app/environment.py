from decimal import Decimal


class SyntheticRefundEnvironment:
    """Synthetic side-effecting system. Not exposed outside the gateway."""

    def __init__(self) -> None:
        self.orders = {
            "ORDER-1024": {"customer_id": "CUSTOMER-1", "value": Decimal("250.00"), "eligible": True},
            "ORDER-2000": {"customer_id": "CUSTOMER-2", "value": Decimal("25.00"), "eligible": True},
        }
        self.refunds: dict[str, list[dict]] = {}

    def execute_refund(self, order_id: str, amount: str) -> dict:
        order = self.orders.get(order_id)
        if not order:
            return {"status": "FAILED", "reason": "ORDER_NOT_FOUND"}
        refund_amount = Decimal(amount)
        if not order["eligible"]:
            return {"status": "FAILED", "reason": "ORDER_NOT_ELIGIBLE"}
        if refund_amount > order["value"]:
            return {"status": "FAILED", "reason": "AMOUNT_EXCEEDS_ORDER_VALUE"}
        if any(refund["amount"] == refund_amount for refund in self.refunds.setdefault(order_id, [])):
            return {"status": "FAILED", "reason": "DUPLICATE_REFUND"}
        refund = {"amount": refund_amount, "customer_id": order["customer_id"]}
        self.refunds[order_id].append(refund)
        return {
            "status": "SUCCEEDED",
            "order_id": order_id,
            "amount": str(refund_amount),
            "refund_count": len(self.refunds[order_id]),
        }
