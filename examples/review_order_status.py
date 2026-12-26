"""Ask a reviewer to authorize exactly one synthetic order lookup."""

from local_gateway import demo_agent, local_gateway


def main():
    with local_gateway(order_status_demo=True) as (api, admin, reviewer), demo_agent(api, "permitted") as reader:
        tenant = {"organization_id": "demo-org"}
        api.post(
            "/api/v1/agents/agent-permitted/policies", params=tenant,
            headers={"Authorization": f"Bearer {admin}"},
            json={"version": "review-reads", "rules": {
                "allow_tools": ["get_order_status"], "deny_tools": [], "allow_orders": ["ORDER-1024"],
                "daily_limit": "100", "approval_threshold": "0", "effect_rules": {"read_only": "REQUIRE_APPROVAL"},
            }},
        ).raise_for_status()

        action = {"order_id": "ORDER-1024", "idempotency_key": "review-one-read"}
        pending = reader.request_order_status_approval(**action)
        if pending.decision != "REQUIRE_APPROVAL" or not pending.approval_id:
            raise RuntimeError("Expected a review request")

        path = f"/api/v1/approvals/{pending.approval_id}"
        auth = {"Authorization": f"Bearer {reviewer}"}
        queue = reader.list_approvals(reviewer_token=reviewer, pending_only=True)
        details = next(item for item in queue if item.id == pending.approval_id)
        print(f"Review {details.tool_name} v{details.tool_version} for {details.agent_id}")
        print(f"{details.order_id} | {details.approval_reason}")
        choice = input("Type approve or reject: ").strip().lower()
        if choice not in ("approve", "reject"):
            raise SystemExit("No review submitted.")
        api.post(f"{path}/{choice}", params=tenant, headers=auth).raise_for_status()

        result = reader.get_order_status(**action, approval_id=pending.approval_id)
        if choice == "approve":
            if result.execution_status != "SUCCEEDED":
                raise RuntimeError("Expected one approved lookup")
            print("Approved lookup:", result.order_status)
            result = reader.get_order_status(**action, approval_id=pending.approval_id)
        if result.decision != "BLOCK" or result.reason_codes != ["INVALID_APPROVAL"]:
            raise RuntimeError("A rejected or consumed approval must block the lookup")
        print("Further access: BLOCKED")
        history = reader.list_approvals(reviewer_token=reviewer)
        reviewed = next(item for item in history if item.id == pending.approval_id)
        print(f"Review history: {reviewed.status}, consumed = {reviewed.consumed_at is not None}")


if __name__ == "__main__":
    main()
