import assert from "node:assert/strict";
import test from "node:test";
import { readActivity } from "../app/agents/activity.mjs";

const session = { organization: "demo-org", token: "admin-test" };
const record = {
  kind: "credential", id: "record", created_at: "2026-12-01T12:30:00",
  outcome: "agent_credential_rotated", tool_name: null,
};

test("activity uses the selected agent and pages without dropping the extra record", async context => {
  const rows = Array.from({ length: 6 }, (_, index) => ({ ...record, id: String(index), credential: "private" }));
  const fetch = context.mock.method(globalThis, "fetch", async () => Response.json(rows));
  const first = await readActivity(session, "agent name", 0);
  const [url, options] = fetch.mock.calls[0].arguments;
  assert.equal(url, "/api/agents/agent%20name/activity?organization_id=demo-org&limit=6&offset=0");
  assert.equal(options.headers.Authorization, "Bearer admin-test");
  assert.equal(options.method, "GET");
  assert.equal(first.more, true);
  assert.equal(first.items.length, 5);
  assert.deepEqual(first.items[0], {
    kind: "Credential", id: "0", timestamp: "2026-12-01T12:30:00Z", outcome: "Credential rotated", tool: null,
  });
  fetch.mock.mockImplementation(async () => Response.json(rows.slice(5)));
  const next = await readActivity(session, "agent name", 1);
  assert.match(fetch.mock.calls[1].arguments[0], /offset=5$/);
  assert.equal(next.items[0].id, "5");
  assert.equal(next.more, false);
});

test("activity filters persist across offsets and reject mismatched results", async context => {
  const filters = { kind: "verification", tool: "issue_refund" };
  const decision = { ...record, kind: filters.kind, tool_name: filters.tool, outcome: "ALLOW" };
  const fetch = context.mock.method(globalThis, "fetch", async () => Response.json([decision]));
  const result = await readActivity(session, "agent", 1, filters);
  assert.equal(fetch.mock.calls[0].arguments[0],
    "/api/agents/agent/activity?organization_id=demo-org&limit=6&offset=5&kind=verification&tool_name=issue_refund");
  assert.equal(result.items[0].kind, "Policy decision");
  for (const other of [{ kind: "execution" }, { tool_name: "get_order_status" }]) {
    fetch.mock.mockImplementation(async () => Response.json([decision, { ...decision, ...other }]));
    await assert.rejects(readActivity(session, "agent", 0, filters), /Invalid activity page/);
  }
});

test("rejects malformed activity without showing a partial page", async context => {
  const fetch = context.mock.method(globalThis, "fetch");
  for (const invalid of [null, { outcome: {} }, { kind: "unknown" }, { created_at: "bad" }, { tool_name: 1 }]) {
    fetch.mock.mockImplementation(async () => Response.json([record, invalid && { ...record, ...invalid }]));
    await assert.rejects(readActivity(session, "agent", 0), /Invalid activity/);
  }
});
