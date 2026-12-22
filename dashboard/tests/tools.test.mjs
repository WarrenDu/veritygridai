import test from "node:test";
import assert from "node:assert/strict";
import { readTools, changeTool } from "../app/tools/api.mjs";

const session = { organization: "demo-org", token: "private-token" };
const tool = { id: "refund", name: "issue_refund", tool_version: "1", active: true, supported: true,
  permission: "issue_refund", side_effect: "financial" };
const snapshot = { organization_id: "demo-org", version: 7, execution_paused: false, tools: [tool] };

test("submits only the selected registration, reviewed versions, state and reason", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(snapshot));
  const current = await readTools(session);
  fetch.mock.mockImplementation(async () => Response.json({ ...snapshot, version: 8, tools: [{ ...tool, active: false }] }));
  const result = await changeTool(session, current.tools[0], current.version, "  Maintenance  ");
  assert.equal(result.tools[0].active, false);
  for (const { arguments: [url, options] } of fetch.mock.calls) {
    assert.equal(url, "/api/organizations/demo-org/tools");
    assert.equal(options.cache, "no-store");
    assert.equal(options.headers.Authorization, "Bearer private-token");
  }
  assert.equal(fetch.mock.calls[0].arguments[1].method, "GET");
  const request = fetch.mock.calls[1].arguments[1];
  assert.equal(request.method, "PUT");
  assert.deepEqual(JSON.parse(request.body), {
    registration_id: "refund", tool_version: "1", expected_version: 7, active: false, reason: "Maintenance",
  });
});

test("rejects mismatched tenants, invalid state and missing settings versions", async t => {
  const fetch = t.mock.method(globalThis, "fetch");
  for (const change of [{ organization_id: "other" }, { version: null }, { tools: [{ ...tool, active: "false" }] }]) {
    fetch.mock.mockImplementation(async () => Response.json({ ...snapshot, ...change }));
    await assert.rejects(readTools(session), /inconsistent/);
  }
});

test("does not retry stale edits", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ detail: "Refresh" }, { status: 409 }));
  await assert.rejects(changeTool(session, tool, 7, "Maintenance"), /Refresh/);
  assert.equal(fetch.mock.callCount(), 1);
});
