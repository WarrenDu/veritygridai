"""Read the refund evidence contract and simulate order access and refund policies."""

from local_gateway import demo_agent, local_gateway


def main():
    with local_gateway(order_status_demo=True) as (api, admin, _), demo_agent(api, "approval") as client:
        # The operator reads evidence requirements and previews rules. The agent only simulates.
        legacy = client.list_agents(admin_token=admin, credential_status="legacy")
        agent = next(item for item in legacy if item.id == "agent-approval")
        snapshot = client.credential_status(admin_token=admin, agent_id=agent.id)
        print(f"Agent credential status: {snapshot.status}")
        contract = client.get_task_contract(admin_token=admin, contract_id="synthetic-refund", version=1)
        print(f"Contract: {contract['contract_id']} v{contract['version']}")
        print(f"Required evidence: {contract['evidence_source']} with status {contract['required_execution_status']}")

        for amount in ("50.00", "150.00"):
            result = client.simulate(
                tool="issue_refund", tool_version="1", parameters={"order_id": "ORDER-1024", "amount": amount},
            )
            print(f"{result.mode} ${amount}: {result.decision} ({result.reason_codes[0]})")

        with demo_agent(api, "permitted") as reader:
            for order_id in ("ORDER-1024", "ORDER-2000"):
                access = reader.simulate(tool="get_order_status", parameters={"order_id": order_id})
                print(f"Order access {order_id}: {access.decision} ({access.reason_codes[0]})")

        # Preview a proposed policy without granting the reader permission to issue refunds.
        rules = {
            "allow_tools": ["get_order_status", "issue_refund"], "deny_tools": [],
            "allow_orders": ["ORDER-1024", "ORDER-2000"],
            "tool_order_scopes": {"issue_refund": {"allow_orders": ["ORDER-1024"]}},
            "daily_limit": "200.00", "approval_threshold": "100.00",
        }
        for tool, extra in (("get_order_status", {}), ("issue_refund", {"amount": "5.00"})):
            preview = api.post(
                "/api/v1/agents/agent-permitted/policies/preview",
                params={"organization_id": "demo-org"}, headers={"Authorization": f"Bearer {admin}"},
                json={"tool": tool, "parameters": {"order_id": "ORDER-2000", **extra}, "rules": rules},
            )
            preview.raise_for_status()
            print(f"Preview {tool} ORDER-2000: {preview.json()['decision']}")

        if client.audit_records(admin_token=admin):
            raise RuntimeError("Unexpected audit entry during read-only example")
        print("No audit events recorded.")


if __name__ == "__main__":
    main()
