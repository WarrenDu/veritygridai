import assert from "node:assert/strict";
import test from "node:test";
import { builderRules, combinedPermission, permission, setAgentPermission, setOrderList, setPermission, setRestriction } from "../app/agents/policy-rules.mjs";

const rules = {
  allow_tools: ["issue_refund", "other"], deny_tools: ["issue_refund"],
  agent_denies: { current: ["get_order_status"] }, agent_allows: { other: ["issue_refund"] },
  allow_orders: [], deny_orders: ["ORDER-2"],
  tool_order_scopes: { issue_refund: { allow_orders: ["ORDER-1"] } },
  daily_limit: "200.00", monthly_limit: null, approval_threshold: "0.00",
};

test("either explicit denial wins over a general or agent grant", () => {
  for (const general of ["unset", "allow", "deny"]) {
    for (const agent of ["unset", "allow", "deny"]) {
      const base = setPermission(rules, "issue_refund", general);
      const draft = setAgentPermission(base, "current", "issue_refund", agent);
      assert.equal(permission(draft, "issue_refund", "current"), agent);
      const expected = general === "deny" || agent === "deny" ? "deny" :
        general === "allow" || agent === "allow" ? "allow" : "unset";
      assert.equal(combinedPermission(draft, "issue_refund", "current"), expected);
      assert.deepEqual(setAgentPermission(draft, "current", "issue_refund", "unset"), base);
    }
  }
});

test("editing conflicting agent rules preserves unrelated tools and other agents", () => {
  const draft = { ...rules, agent_allows: { ...rules.agent_allows, current: ["other", "get_order_status"] } };
  assert.equal(permission(draft, "get_order_status", "current"), "deny");
  const grant = setAgentPermission(draft, "current", "get_order_status", "allow");
  assert.equal("agent_denies" in grant, false);
  assert.deepEqual(grant.agent_allows, draft.agent_allows);
  const reset = setAgentPermission(grant, "current", "get_order_status", "unset");
  assert.deepEqual(reset.agent_allows, { other: ["issue_refund"], current: ["other"] });
  assert.deepEqual(draft.agent_denies, { current: ["get_order_status"] });
});

test("removing the last allowed order keeps the restriction until explicitly cleared", () => {
  const empty = setOrderList(rules, "issue_refund", "allow_orders", []);
  assert.deepEqual(empty.tool_order_scopes.issue_refund.allow_orders, []);
  const cleared = setOrderList(empty, "issue_refund", "allow_orders", null);
  assert.equal("tool_order_scopes" in cleared, false);
  assert.deepEqual(cleared.allow_orders, []);
  assert.deepEqual(cleared.deny_orders, ["ORDER-2"]);
  assert.deepEqual(rules.tool_order_scopes.issue_refund.allow_orders, ["ORDER-1"]);
});

test("order restrictions change only the selected list and preserve exceptions", () => {
  const shared = setOrderList(rules, null, "allow_orders", null);
  const denied = setOrderList(shared, "get_order_status", "deny_orders", ["ORDER-3"]);
  const both = setOrderList(denied, "get_order_status", "allow_orders", ["ORDER-1"]);
  const reset = setOrderList(both, "get_order_status", "allow_orders", null);
  assert.deepEqual(reset, denied);
  assert.deepEqual(setOrderList(reset, "get_order_status", "deny_orders", []), { ...rules, allow_orders: null });
});

test("malformed order lists are left for the JSON editor", () => {
  for (const invalid of [{ deny_orders: null }, { allow_orders: "ORDER-1" }, { tool_order_scopes: [] },
    { tool_order_scopes: { issue_refund: { allow_orders: [42] } } }]) {
    assert.equal(builderRules(JSON.stringify({ ...rules, ...invalid })), null);
  }
});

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
