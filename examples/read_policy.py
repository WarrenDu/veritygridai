"""Read the refund evidence contract and simulate an action without writing it."""

from local_gateway import demo_agent, local_gateway


def main():
    with local_gateway() as (api, admin, _), demo_agent(api, "approval") as client:
        # The operator reads the evidence requirements. The agent only simulates.
        contract = client.get_task_contract(admin_token=admin, contract_id="synthetic-refund", version=1)
        print(f"Contract: {contract['contract_id']} v{contract['version']}")
        print(f"Required evidence: {contract['evidence_source']} with status {contract['required_execution_status']}")

        for amount in ("50.00", "150.00"):
            result = client.simulate(
                tool="issue_refund", tool_version="1", parameters={"order_id": "ORDER-1024", "amount": amount},
            )
            print(f"{result.mode} ${amount}: {result.decision} ({result.reason_codes[0]})")

        if client.audit_records(admin_token=admin):
            raise RuntimeError("Unexpected audit entry during read-only example")
        print("No audit events recorded.")


if __name__ == "__main__":
    main()
