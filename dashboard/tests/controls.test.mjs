import assert from "node:assert/strict";
import test from "node:test";
import { readControls, setExecutionPaused } from "../app/controls/api.mjs";

const session = { organization: "org#1", token: "admin-test" };

test("reads current controls with the organization in the path and caching disabled", async (context) => {
  const control = { execution_paused: false, version: 1 };
  const fetch = context.mock.method(globalThis, "fetch", async () => Response.json(control));

  assert.deepEqual(await readControls(session), control);
  assert.deepEqual(fetch.mock.calls[0].arguments, [
    "/api/organizations/org%231/controls",
    {
      method: "GET", body: undefined, cache: "no-store",
      headers: { Authorization: "Bearer admin-test", "Content-Type": "application/json" },
    },
  ]);
});

test("posts explicit pause and resume actions with their respective reasons", async (context) => {
  const fetch = context.mock.method(globalThis, "fetch", async (url) => Response.json({
    execution_paused: url.endsWith("/pause"),
  }));

  assert.deepEqual(await setExecutionPaused(session, true, "  Incident review  "), { execution_paused: true });
  assert.deepEqual(await setExecutionPaused(session, false, "Review complete"), { execution_paused: false });
  assert.deepEqual(fetch.mock.calls.map(({ arguments: [url, { method, body }] }) => [url, method, JSON.parse(body)]), [
    ["/api/organizations/org%231/pause", "POST", { reason: "Incident review" }],
    ["/api/organizations/org%231/resume", "POST", { reason: "Review complete" }],
  ]);
});

test("surfaces rejected credentials and unavailable execution controls", async (context) => {
  const fetch = context.mock.method(globalThis, "fetch", async () => Response.json({}, { status: 401 }));
  await assert.rejects(readControls(session), /admin token was rejected/);

  fetch.mock.mockImplementation(async () => Response.json({
    detail: "Organization execution controls are unavailable",
  }, { status: 503 }));
  await assert.rejects(setExecutionPaused(session, true, "Incident review"), /execution controls are unavailable/);
});
