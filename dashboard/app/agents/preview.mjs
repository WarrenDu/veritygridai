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
    decision: result.decision,
    ...decisions[result.decision],
    action: tool === "get_order_status" ? "Order lookup" : "Refund",
    explanation: result.explanation,
    reasons: result.reason_codes.join(", "),
  };
}

export const scenarioLimit = 10;

export async function previewScenarios(scenarios, evaluate) {
  if (!scenarios.length || scenarios.length > scenarioLimit) {
    throw new Error(`Preview between 1 and ${scenarioLimit} scenarios.`);
  }
  const totals = { ALLOW: 0, BLOCK: 0, REQUIRE_APPROVAL: 0 };
  const results = [];
  // Keep at most one comparison (two independent requests) in flight.
  for (const [index, { mode, orderId, amount }] of scenarios.entries()) {
    try {
      const actions = previewActions(mode, orderId, amount);
      const outcomes = await Promise.all(actions.map(async request => ({
        ...previewSummary(request.tool, await evaluate(request)),
        scenario: index + 1, orderId, amount: request.parameters.amount,
      })));
      for (const outcome of outcomes) {
        totals[outcome.decision]++;
        results.push(outcome);
      }
    } catch (error) {
      throw new Error(`Scenario ${index + 1} could not be previewed. ${error.message}`);
    }
  }
  return { totals, results };
}
