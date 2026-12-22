import assert from "node:assert/strict";
import test from "node:test";
import { previewActions, previewSummary } from "../app/agents/preview.mjs";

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
