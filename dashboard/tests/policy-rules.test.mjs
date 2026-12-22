import assert from "node:assert/strict";
import test from "node:test";
import { builderRules, permission, setPermission, setRestriction } from "../app/agents/policy-rules.mjs";

const rules = {
  allow_tools: ["issue_refund", "other"], deny_tools: ["issue_refund"],
  agent_denies: { current: ["get_order_status"] }, agent_allows: { other: ["issue_refund"] },
  allow_orders: [], deny_orders: ["ORDER-2"],
  tool_order_scopes: { issue_refund: { allow_orders: ["ORDER-1"] } },
  daily_limit: "200.00", monthly_limit: null, approval_threshold: "0.00",
};

test("explicit denial wins over a duplicated grant until the permission is changed", () => {
  assert.equal(permission(rules, "issue_refund"), "deny");
  const next = setPermission(rules, "issue_refund", "allow");
  assert.equal(permission(next, "issue_refund"), "allow");
  assert.deepEqual(next.allow_tools, ["other", "issue_refund"]);
  assert.deepEqual(next.deny_tools, []);
  assert.equal(permission(rules, "issue_refund"), "deny");
});

test("permission edits preserve advanced fields and unrelated tools", () => {
  const draft = builderRules(JSON.stringify(rules));
  const blocked = setPermission(draft, "get_order_status", "deny");
  assert.deepEqual(blocked, { ...rules, deny_tools: ["issue_refund", "get_order_status"] });
  assert.deepEqual(setPermission(blocked, "get_order_status", "unset"), rules);
});

test("effect restrictions are independent of grants and other categories", () => {
  const draft = { ...rules, effect_rules: { write: "BLOCK" } };
  const read = setRestriction(draft, "read_only", "REQUIRE_APPROVAL");
  const both = setRestriction(read, "financial", "BLOCK");
  assert.deepEqual(both.effect_rules, { write: "BLOCK", read_only: "REQUIRE_APPROVAL", financial: "BLOCK" });
  assert.deepEqual(setRestriction(both, "financial", ""), read);
  assert.deepEqual(setRestriction(read, "read_only", ""), draft);
  assert.deepEqual(setRestriction(setRestriction(rules, "financial", "BLOCK"), "financial", ""), rules);
});

test("incomplete JSON and malformed builder fields stay in the JSON editor", () => {
  for (const text of ["{", "null", "[]", "{}"]) assert.equal(builderRules(text), null);
  for (const change of [{ allow_tools: null }, { deny_tools: [1] }, { effect_rules: { financial: "ALLOW" } },
    { agent_denies: { agent: "other" } }, { daily_limit: {} }]) {
    assert.equal(builderRules(JSON.stringify({ ...rules, ...change })), null);
  }
});
