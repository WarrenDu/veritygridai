import assert from "node:assert/strict";
import test from "node:test";
import { readOverview, summarize, initial, transition } from "../app/overview/model.mjs";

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
