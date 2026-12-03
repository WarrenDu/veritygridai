import assert from "node:assert/strict";
import test from "node:test";
import { budgetUtilization, readBudget } from "../app/agents/budget-api.mjs";

test("loads the selected agent's budget with organization admin authentication", async (context) => {
  const budget = { daily: { spent: "10.25" }, monthly: { spent: "25.50" } };
  const fetch = context.mock.method(globalThis, "fetch", async () => Response.json(budget));

  assert.deepEqual(await readBudget({ organization: "demo-org", token: "admin-test" }, "agent #1"), budget);
  const [url, { method, headers, cache }] = fetch.mock.calls[0].arguments;
  assert.equal(url, "/api/agents/agent%20%231/budget?organization_id=demo-org");
  assert.equal(method, "GET");
  assert.equal(headers.Authorization, "Bearer admin-test");
  assert.equal(cache, "no-store");
});

test("shows bounded utilization only when a limit is configured", () => {
  assert.equal(budgetUtilization({ spent: "25.50", limit: "102.00" }), 25);
  assert.equal(budgetUtilization({ spent: "10.00", reserved: "40.00", limit: "100.00" }), 50);
  assert.equal(budgetUtilization({ spent: "0.00", limit: "100.00" }), 0);
  assert.equal(budgetUtilization({ spent: "125.00", limit: "100.00" }), 100);
  assert.equal(budgetUtilization({ spent: "25.50", limit: null }), null);
});
