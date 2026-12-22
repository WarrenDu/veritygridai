const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

export function approvalSummary(request) {
  const { tool_name: tool, tool_version: version, side_effect: effect, approval_reason: reason } = request;
  const status = request.consumed_at ? "USED" : request.status;
  if (tool === "get_order_status" && version === "1" && effect === "read_only" &&
      reason === "EFFECT_APPROVAL_REQUIRED") {
    return {
      status, action: "Order lookup", label: "Read-only access", value: "Order status",
      reason: "The policy requires human review before this agent can check the order status. Approval permits one lookup attempt.",
      approve: "Approve one lookup",
    };
  }

  // Refunds created before contract metadata was recorded remain reviewable.
  const legacy = version == null && effect == null && reason == null;
  if (tool === "issue_refund" && (legacy || (version === "1" && effect === "financial"))) {
    const threshold = request.policy_rules?.approval_threshold;
    const value = money.format(Number(request.parameters.amount));
    let message = "The gateway required human approval for this request.";
    if (reason === "EFFECT_APPROVAL_REQUIRED") {
      message = "The policy requires approval for every financial action.";
    } else if (reason === "HUMAN_APPROVAL_REQUIRED" && threshold != null) {
      message = `This refund exceeded the policy’s ${money.format(Number(threshold))} approval threshold.`;
    }
    return { status, action: `Refund ${value}`, label: "Refund amount", value, reason: message, approve: "Approve" };
  }

  return {
    status, action: "Unknown action", label: "Unrecognized contract", value: tool,
    reason: "Check the tool version and side effect with an administrator before proceeding.",
  };
}
