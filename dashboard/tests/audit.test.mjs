import assert from "node:assert/strict";
import test from "node:test";
import { readAuditPage, verifyAuditChain } from "../app/audit/api.mjs";

const session = { organization: "demo-org", token: "admin-test" };

test("uses the last visible sequence as the next cursor for filtered records", async (context) => {
  const records = Array.from({ length: 21 }, (_, index) => ({ sequence: (index + 1) * 3 }));
  const fetch = context.mock.method(globalThis, "fetch", async () => Response.json(records));

  const page = await readAuditPage(session, 1, "tool_executed");
  assert.deepEqual(page, { records: records.slice(0, 20), nextCursor: 60 });
  assert.equal(fetch.mock.calls[0].arguments[0],
    "/api/audit/records?organization_id=demo-org&limit=21&after_sequence=1&event=tool_executed");

  fetch.mock.mockImplementation(async () => Response.json(records.slice(20)));
  assert.deepEqual(await readAuditPage(session, page.nextCursor, "tool_executed"), {
    records: [{ sequence: 63 }], nextCursor: null,
  });
});

test("authenticates chain verification and preserves an invalid result", async (context) => {
  const fetch = context.mock.method(globalThis, "fetch", async () => Response.json({ valid: false }));

  assert.deepEqual(await verifyAuditChain(session), { valid: false });
  const [url, { method, headers }] = fetch.mock.calls[0].arguments;
  assert.equal(url, "/api/audit/verify?organization_id=demo-org");
  assert.equal(method, "GET");
  assert.equal(headers.Authorization, "Bearer admin-test");
});
