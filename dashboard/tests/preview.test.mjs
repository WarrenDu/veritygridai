import assert from "node:assert/strict";
import test from "node:test";
import { previewActions, previewScenarios, previewSummary, scenarioLimit } from "../app/agents/preview.mjs";

test("preview comparison preserves the decimal string and sends only the order ID for a lookup", () => {
  const lookup = { tool: "get_order_status", parameters: { order_id: "ORDER-1" } };
  const refund = { tool: "issue_refund", parameters: { order_id: "ORDER-1", amount: "5.00" } };
  assert.deepEqual(previewActions("both", "ORDER-1", "5.00"), [lookup, refund]);
  assert.deepEqual(previewActions("get_order_status", "ORDER-1", "5.00"), [lookup]);
  assert.deepEqual(previewActions("issue_refund", "ORDER-1", "5.00"), [refund]);
  assert.throws(() => previewActions("unknown", "ORDER-1", "5.00"));
});

const response = {
  mode: "POLICY_PREVIEW", decision: "REQUIRE_APPROVAL",
  explanation: "Review needed", reason_codes: ["EFFECT_APPROVAL_REQUIRED"],
};

test("policy results label the action, outcome and gateway reason", () => {
  const review = previewSummary("get_order_status", response);
  assert.equal(review.action, "Order lookup");
  assert.equal(review.label, "Review required");
  assert.equal(review.reasons, "EFFECT_APPROVAL_REQUIRED");
  const blocked = previewSummary("issue_refund", { ...response, decision: "BLOCK" });
  assert.equal(blocked.action, "Refund");
  assert.equal(blocked.label, "Block");
  assert.equal(previewSummary("issue_refund", { ...response, decision: "ALLOW" }).label, "Allow");
});

test("invalid and non-preview results cannot be presented as draft decisions", () => {
  for (const invalid of [{ mode: "SIMULATION" }, { decision: "unknown" }, { decision: ["ALLOW"] },
    { reason_codes: [] }, { reason_codes: [null] }, { explanation: null }]) {
    assert.throws(() => previewSummary("get_order_status", { ...response, ...invalid }));
  }
});

test("mixed scenarios keep input order, omit lookup amounts and total each action", async () => {
  const scenarios = [
    { mode: "both", orderId: "ORDER-1", amount: "150.00" },
    { mode: "issue_refund", orderId: "ORDER-2", amount: "2.00" },
  ];
  const calls = [];
  const preview = await previewScenarios(scenarios, async request => {
    calls.push(request);
    if (request.tool === "get_order_status") {
      await new Promise(resolve => setTimeout(resolve, 5));
      return { ...response, decision: "ALLOW" };
    }
    return request.parameters.order_id === "ORDER-1" ? response : { ...response, decision: "BLOCK" };
  });
  assert.equal(calls.length, 3);
  assert.deepEqual(calls[0].parameters, { order_id: "ORDER-1" });
  assert.deepEqual(preview.totals, { ALLOW: 1, REQUIRE_APPROVAL: 1, BLOCK: 1 });
  assert.deepEqual(preview.results.map(r => [r.scenario, r.orderId, r.amount, r.decision]), [
    [1, "ORDER-1", undefined, "ALLOW"], [1, "ORDER-1", "150.00", "REQUIRE_APPROVAL"],
    [2, "ORDER-2", "2.00", "BLOCK"],
  ]);
});

test("a failed preview identifies the scenario and stops before later requests", async () => {
  let attempts = 0;
  const scenarios = Array(3).fill({ mode: "get_order_status", orderId: "ORDER-1" });
  await assert.rejects(previewScenarios(scenarios, async () => {
    attempts++;
    return attempts === 2 ? { ...response, mode: "SIMULATION" } : response;
  }), /Scenario 2.*invalid policy preview/);
  assert.equal(attempts, 2);
});

test("empty and oversized runs fail before dispatch", async () => {
  for (const rows of [[], Array(scenarioLimit + 1).fill({ mode: "both" })]) {
    await assert.rejects(previewScenarios(rows, () => assert.fail("Unexpected request")), /Preview between/);
  }
});
