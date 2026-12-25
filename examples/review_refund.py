"""Submit a synthetic refund, review it as a human and retry the same action."""

from local_gateway import demo_agent, local_gateway


def review(api, reviewer, approval_id):
    # This step belongs in an operator process in a deployed integration.
    path = f"/api/v1/approvals/{approval_id}"
    auth = {"headers": {"Authorization": f"Bearer {reviewer}"}, "params": {"organization_id": "demo-org"}}
    response = api.get(path, **auth)
    response.raise_for_status()
    request = response.json()
    parameters = request["parameters"]
    print(f"Review {request['tool_name']} v{request['tool_version']} for {request['agent_id']}")
    print(f"{parameters['order_id']} | ${parameters['amount']} | {request['approval_reason']}")
    choice = input("Type approve or reject: ").strip().lower()
    if choice not in ("approve", "reject"):
        raise SystemExit("No review submitted. Enter approve or reject on the next run.")
    response = api.post(f"{path}/{choice}", **auth)
    response.raise_for_status()
    return choice


def main():
    parameters = {"order_id": "ORDER-1024", "amount": "150.00"}
    action = {"tool": "issue_refund", "parameters": parameters, "idempotency_key": "example-refund-1024"}
    with local_gateway() as (api, admin, reviewer):
        with demo_agent(api, "unauthorized") as restricted:
            denied = restricted.execute(tool="issue_refund", parameters=parameters, idempotency_key="denied-request")
            if denied.decision != "BLOCK" or denied.execution_status != "BLOCKED":
                raise RuntimeError("Expected the restricted agent to be blocked")
            print(f"Restricted agent: {denied.decision} ({denied.data['reason_codes'][0]})")

        with demo_agent(api, "approval") as agent:
            pending = agent.execute(**action)
            if pending.decision != "REQUIRE_APPROVAL" or not pending.approval_id:
                raise RuntimeError("Expected a pending approval")
            before = agent.organization_overview(admin_token=admin)
            print(f"Pending approvals before review: {before.pending_approvals}")
            choice = review(api, reviewer, pending.approval_id)

            # Preserve the session, parameters and key through review and every retry.
            result = agent.execute(**action, approval_id=pending.approval_id)
            if choice == "reject":
                if result.execution_status != "BLOCKED" or result.data["reason_codes"] != ["INVALID_APPROVAL"]:
                    raise RuntimeError("Expected the rejected approval to be unusable")
                print("Rejected retry: BLOCKED (INVALID_APPROVAL)")
            else:
                if result.execution_status != "SUCCEEDED":
                    raise RuntimeError("Expected a successful synthetic refund")
                execution_id = result.data["execution_id"]
                print(f"Approved refund: SUCCEEDED ({execution_id})")
                retry = agent.execute(**action, approval_id=pending.approval_id)
                if retry.data != result.data:
                    raise RuntimeError("Exact retry returned a different result")
                print(f"Exact retry: SUCCEEDED ({retry.data['execution_id']})")

                evidence = agent.verify_task(
                    admin_token=admin, contract_id="synthetic-refund", version=1,
                    expected_outcome=action["parameters"], execution_id=execution_id,
                )
                if evidence["status"] != "VERIFIED":
                    raise RuntimeError("Refund evidence did not match")
                print("Refund evidence: VERIFIED")

            approvals = agent.agent_activity(admin_token=admin, kind="approval", tool_name="issue_refund")
            approval = next(item for item in approvals if item.id == pending.approval_id)
            print(f"Approval activity: {approval.outcome}")
            events = agent.audit_records(admin_token=admin)
            count = sum(row["payload"]["event"] == "tool_executed" for row in events)
            if count != (1 if choice == "approve" else 0):
                raise RuntimeError("Unexpected execution count")
            print(f"Recorded executions: {count}")
            personal = agent.agent_refund_budget(admin_token=admin)
            after = agent.organization_overview(admin_token=admin)
            print(f"Pending approvals after review: {after.pending_approvals}")
            print(f"Agent daily spending: ${personal.daily.spent:.2f}")
            print(f"Organization daily spending: ${after.budget.daily.spent:.2f}")


if __name__ == "__main__":
    main()
