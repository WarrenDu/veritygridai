"""Execute a tenant-scoped synthetic order read and retry it with the same key."""

from local_gateway import demo_agent, local_gateway


def main():
    with local_gateway(order_status_demo=True) as (api, admin, _), demo_agent(api, "permitted") as reader:
        action = {
            "order_id": "ORDER-1024",
            "idempotency_key": "example-order-read",
        }
        result = reader.get_order_status(**action)
        if result.execution_status != "SUCCEEDED":
            raise RuntimeError("Expected the permitted order read to succeed")
        print("ORDER-1024:", result.order_status)

        retry = reader.get_order_status(**action)
        if retry != result:
            raise RuntimeError("The retry did not match the original read")
        print("Exact retry returned the same execution ID.")

        denied = reader.get_order_status(order_id="ORDER-2000", idempotency_key="outside-scope")
        if denied.decision != "BLOCK" or denied.order_status is not None:
            raise RuntimeError("Expected the out-of-scope order read to be blocked")
        print("ORDER-2000:", denied.reason_codes[0])
        events = reader.audit_records(admin_token=admin)
        if sum(row["payload"]["event"] == "tool_executed" for row in events) != 1:
            raise RuntimeError("Expected one recorded execution")


if __name__ == "__main__":
    main()
