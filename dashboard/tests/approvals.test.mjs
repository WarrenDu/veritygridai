import assert from "node:assert/strict";
import test from "node:test";
import { approvalSummary } from "../app/approvals.mjs";

const lookup = {
  tool_name: "get_order_status", tool_version: "1", side_effect: "read_only",
  approval_reason: "EFFECT_APPROVAL_REQUIRED", status: "PENDING", parameters: { order_id: "ORDER-1" },
};

test("the same policy reason distinguishes a read from a refund", () => {
  const read = approvalSummary(lookup);
  assert.equal(read.action, "Order lookup");
  assert.equal(read.approve, "Approve one lookup");
  assert.match(read.reason, /one lookup attempt/);
  const refund = approvalSummary({
    ...lookup, tool_name: "issue_refund", side_effect: "financial", parameters: { amount: "5.00" },
  });
  assert.equal(refund.action, "Refund $5.00");
  assert.match(refund.reason, /financial/);
});

test("approval and consumption are distinct", () => {
  const approved = { ...lookup, status: "APPROVED" };
  assert.equal(approvalSummary(approved).status, "APPROVED");
  assert.equal(approvalSummary({ ...approved, consumed_at: "2026-01-01T00:03:00Z" }).status, "USED");
});

test("unknown read contracts have no approval action, while legacy refunds remain reviewable", () => {
  for (const change of [{ tool_version: "2" }, { side_effect: "financial" }, { approval_reason: null }]) {
    assert.equal(approvalSummary({ ...lookup, ...change }).approve, undefined);
  }
  assert.equal(approvalSummary({ tool_name: "issue_refund", parameters: { amount: "10" } }).approve, "Approve");
});
