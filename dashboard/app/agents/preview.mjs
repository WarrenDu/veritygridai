export function previewActions(mode, orderId, amount) {
  const lookup = { tool: "get_order_status", parameters: { order_id: orderId } };
  const refund = { tool: "issue_refund", parameters: { order_id: orderId, amount } };
  switch (mode) {
    case "get_order_status": return [lookup];
    case "issue_refund": return [refund];
    case "both": return [lookup, refund];
    default: throw new Error("Choose an action to preview.");
  }
}

const decisions = {
  ALLOW: { label: "Allow", style: "approved" },
  BLOCK: { label: "Block", style: "rejected" },
  REQUIRE_APPROVAL: { label: "Review required", style: "pending" },
};

export function previewSummary(tool, result) {
  if (result?.mode !== "POLICY_PREVIEW" || typeof result.decision !== "string" || !Object.hasOwn(decisions, result.decision) ||
      typeof result.explanation !== "string" || !Array.isArray(result.reason_codes) ||
      !result.reason_codes.length || !result.reason_codes.every(code => typeof code === "string" && code.trim())) {
    throw new Error("The gateway returned an invalid policy preview.");
  }
  return {
    ...decisions[result.decision],
    action: tool === "get_order_status" ? "Order lookup" : "Refund",
    explanation: result.explanation,
    reasons: result.reason_codes.join(", "),
  };
}
