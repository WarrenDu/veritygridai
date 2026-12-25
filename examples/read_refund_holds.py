"""Compare organization and agent holds without contacting a payment provider."""

from local_gateway import demo_agent, local_gateway


def main():
    with local_gateway() as (api, admin, _), demo_agent(api, "permitted") as agent:
        from app.downstream import Idempotency
        from app.tool_registry import REFUND_V1

        class PendingAdapter:
            adapter_id = "local-pending"
            contract = REFUND_V1
            idempotency = Idempotency.BOUNDED
            supports_recovery_replay = False
            submissions = 0

            def submit(self, *args):
                self.submissions += 1
                return None

            def lookup(self, *args):
                raise RuntimeError("Listing holds must not contact the adapter")

        adapter = PendingAdapter()
        api.app.state.downstream_refunds = adapter
        result = agent.execute(
            tool="issue_refund", parameters={"order_id": "ORDER-1024", "amount": "50.25"},
            idempotency_key="local-hold",
        )
        if result.execution_status != "PENDING":
            raise RuntimeError("Expected an unresolved refund")

        with demo_agent(api, "approval") as other:
            other.execute(
                tool="issue_refund", parameters={"order_id": "ORDER-1024", "amount": "5.00"},
                idempotency_key="local-hold-other",
            )

        # Keep this administrator step in a separate trusted process in a deployment.
        all_holds = agent.list_refund_holds(admin_token=admin)
        if len(all_holds) != 2 or {hold.agent_id for hold in all_holds} != {"agent-permitted", "agent-approval"}:
            raise RuntimeError("Expected one open hold per agent")
        holds = agent.list_refund_holds(admin_token=admin, agent_id="agent-permitted")
        if holds != [hold for hold in all_holds if hold.agent_id == "agent-permitted"]:
            raise RuntimeError("Unexpected agent reservations")
        if agent.list_refund_holds(admin_token=admin) != all_holds or adapter.submissions != 2:
            raise RuntimeError("Unexpected change while inspecting pending refunds")
        print(f"Organization holds: {len(all_holds)}")
        print(f"Open reservation: ${holds[0].amount:.2f} for {holds[0].agent_id}")
        print("Refund outcome remains unknown.")


if __name__ == "__main__":
    main()
