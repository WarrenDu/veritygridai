import assert from "node:assert/strict";
import test from "node:test";
import { readOverview, summarize, initial, transition } from "../app/overview/model.mjs";
import { budgetChange, saveBudget, readHolds } from "../app/overview/budget.mjs";

test("require a reason and explicit removal, preserving exact decimal amounts", () => {
  for (const invalid of ["", " ", "0", "-1", "0.0001", "1e3", "12345678901234567"]) {
    assert.throws(() => budgetChange(invalid, null, "test", 1));
  }
  assert.throws(() => budgetChange(null, null, "  ", 1));
  assert.throws(() => budgetChange(null, null, "test", undefined));
  assert.deepEqual(budgetChange("9999999999999999.99", null, "  Team cap ", 4),
    { daily_limit: "9999999999999999.99", monthly_limit: null, reason: "Team cap", expected_version: 4 });
});

test("budget edits submit once and surface conflicts without retry", async t => {
  const change = budgetChange(null, "100", "Monthly only", 2);
  const request = t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "/api/organizations/demo-org/budget");
    assert.equal(options.method, "PUT");
    assert.deepEqual(JSON.parse(options.body), change);
    return Response.json({ detail: "Refresh before editing" }, { status: 409 });
  });
  await assert.rejects(saveBudget({ organization: "demo-org", token: "test" }, change), /Refresh/);
  assert.equal(request.mock.callCount(), 1);
});

test("refund holds are read-only and paginated within the organization", async t => {
  t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "/api/refund-holds?organization_id=demo-org&limit=11&offset=10");
    assert.equal(options.method, "GET");
    return Response.json([]);
  });
  assert.deepEqual(await readHolds({ organization: "demo-org", token: "test" }, 10), []);
});

test("agent holds use the selected ID and reject mixed pages including the extra row", async t => {
  const session = { organization: "demo-org", token: "test" };
  const row = { operation_id: "op", agent_id: "agent #1", order_id: "ORDER-1", amount: "5.00",
    reserved_at: "2026-12-01T12:00:00Z" };
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json([row]));
  assert.deepEqual(await readHolds(session, 10, row.agent_id), [row]);
  assert.equal(fetch.mock.calls[0].arguments[0],
    "/api/refund-holds?organization_id=demo-org&limit=11&offset=10&agent_id=agent+%231");
  const mixed = [...Array(10).fill(row), { ...row, agent_id: "other" }];
  fetch.mock.mockImplementation(async () => Response.json(mixed));
  await assert.rejects(readHolds(session, 0, row.agent_id), /Unexpected refund holds/);
  fetch.mock.mockImplementation(async () => Response.json([{ ...row, reserved_at: "invalid" }]));
  await assert.rejects(readHolds(session, 0), /Unexpected refund holds/);
});

test("counts decisions independently of pending approvals and handles empty days", () => {
  assert.deepEqual(summarize([]), { total: 0, allowed: 0, blocked: 0, review: 0, peak: 0 });
  assert.deepEqual(summarize([{ allowed: 2, blocked: 3, review: 0 }, { allowed: 1, blocked: 0, review: 1 }]),
    { total: 7, allowed: 3, blocked: 3, review: 1, peak: 5 });
});

test("loading, refresh failure and disconnect never show stale data as a new result", () => {
  const loading = transition(initial, { type: "load" });
  assert.equal(loading.busy, true);
  const ready = transition(loading, { type: "success", data: { active_agents: 4 }, days: 7 });
  const failed = transition(transition(ready, { type: "load" }), { type: "failure", error: "Offline" });
  assert.equal(failed.busy, false);
  assert.equal(failed.error, "Offline");
  assert.equal(failed.days, 7);
  assert.equal(failed.data.active_agents, 4);
  assert.deepEqual(transition(failed, { type: "disconnect" }), initial);
});

test("encodes tenant, sends admin credentials only in headers and rejects unauthorized access", async t => {
  t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "/api/organizations/team%20A/overview?days=30");
    assert.equal(options.headers.Authorization, "Bearer private-token");
    assert.equal(options.cache, "no-store");
    return new Response("{}", { status: 401 });
  });
  await assert.rejects(readOverview({ organization: "team A", token: "private-token" }, 30), /admin token/);
});
