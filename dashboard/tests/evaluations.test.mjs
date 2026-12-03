import assert from "node:assert/strict";
import test from "node:test";
import { filterScenarios, runRefundEvaluation } from "../app/evaluations/api.mjs";

test("runs the synthetic evaluation with the tenant admin token and no stored response", async (context) => {
  const report = { total: 50, passed: 50, failed: 0 };
  const fetch = context.mock.method(globalThis, "fetch", async () => Response.json(report));

  assert.deepEqual(await runRefundEvaluation({ organization: "demo-org", token: "admin-test" }), report);
  const [url, { method, headers, cache, body }] = fetch.mock.calls[0].arguments;
  assert.equal(url, "/api/evaluations/synthetic-refund?organization_id=demo-org");
  assert.equal(method, "POST");
  assert.equal(headers.Authorization, "Bearer admin-test");
  assert.equal(cache, "no-store");
  assert.equal(body, undefined);
});

test("failed-only filtering retains reason mismatches and excludes correctly rejected evidence", () => {
  const expected = { status: "NOT_VERIFIED", reason_code: "EVIDENCE_NOT_FOUND" };
  const correctlyRejected = { scenario: "missing-evidence", passed: true, expected, actual: expected };
  const mismatch = {
    scenario: "wrong-reason", passed: false, expected,
    actual: { status: "NOT_VERIFIED", reason_code: "INVALID_EVIDENCE" },
  };
  const rows = [correctlyRejected, mismatch];

  assert.deepEqual(filterScenarios(rows, { failedOnly: true, search: "" }), [mismatch]);
  assert.deepEqual(filterScenarios(rows, { failedOnly: false, search: "  invalid_EVIDENCE " }), [mismatch]);
  assert.deepEqual(filterScenarios(rows, { failedOnly: false, search: "missing-evidence" }), [correctlyRejected]);
  assert.deepEqual(filterScenarios(rows, { failedOnly: true, search: "missing-evidence" }), []);
});
