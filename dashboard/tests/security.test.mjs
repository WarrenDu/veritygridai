import test from "node:test";
import assert from "node:assert/strict";
import { readSecurityReport } from "../app/security/model.mjs";

const session = { token: "private-value", organization: "org-one" };
const overview = {
  active_agents: 2, pending_approvals: 1, execution_paused: false,
  budget: { version: 4, as_of: "2026-01-01T00:00:00Z", daily: { limit: null }, monthly: { limit: "125.50" } },
  extra: "private-value",
};
const audit = { checkpoint: { status: "not_configured" }, organization_id: "org-one", valid: true, verified_records: 4, extra: "private-value" };

test("uses admin GET requests and omits credentials and unexpected fields from the report", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async url => Response.json(url.includes("overview") ? overview : audit));
  const report = await readSecurityReport(session);
  assert.equal(report.audit_status, "verified");
  assert.equal(report.daily_limit_usd, null);
  assert.equal(report.monthly_limit_usd, "125.50");
  assert.ok(!JSON.stringify(report).includes(session.token));
  assert.deepEqual(fetch.mock.calls.map(call => call.arguments[0]), [
    "/api/organizations/org-one/overview?days=7", "/api/audit/verify?organization_id=org-one&include_checkpoint=true",
  ]);
  for (const { arguments: [, options] } of fetch.mock.calls) {
    assert.equal(options.method, "GET");
    assert.equal(options.cache, "no-store");
    assert.equal(options.headers.Authorization, "Bearer " + session.token);
  }
});

test("distinguishes failed verification from an empty audit trail", async t => {
  let result = { ...audit, verified_records: 0 };
  t.mock.method(globalThis, "fetch", async url => Response.json(url.includes("overview") ? overview : result));
  assert.equal((await readSecurityReport(session)).audit_status, "empty");
  result = { ...audit, valid: false, verified_records: null };
  assert.equal((await readSecurityReport(session)).audit_status, "failed");
});

test("rejects mixed tenants, incomplete checks and malformed counts", async t => {
  let result;
  t.mock.method(globalThis, "fetch", async url => Response.json(url.includes("overview") ? overview : result));
  for (const change of [{ organization_id: "another" }, { verified_records: -1 }, { valid: "true" },
    { verified_records: undefined }, { valid: false }]) {
    result = { ...audit, ...change };
    await assert.rejects(readSecurityReport(session), /inconsistent/);
  }
});

test("a rejected login stops before audit verification", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({}, { status: 401 }));
  await assert.rejects(readSecurityReport(session), /rejected/);
  assert.equal(fetch.mock.callCount(), 1);
});

test("separates prefix coverage from full-chain validity and excludes verification material", async t => {
  const checkpoint = { status: "verified", sequence: 3, signed_at: "2026-01-01T00:00:00Z", signature: "private-value" };
  const result = { ...audit, checkpoint };
  t.mock.method(globalThis, "fetch", async url => Response.json(url.includes("overview") ? overview : result));
  const report = await readSecurityReport(session);
  assert.deepEqual(report.checkpoint, {
    status: "verified", sequence: 3, signed_at: "2026-01-01T00:00:00.000Z", later_records: 1,
  });
  result.valid = false;
  result.verified_records = null;
  assert.equal((await readSecurityReport(session)).checkpoint.later_records, null);
  for (const status of ["unavailable", "failed", "not_configured"]) {
    result.checkpoint = { ...checkpoint, status };
    assert.deepEqual((await readSecurityReport(session)).checkpoint, { status });
  }
});

test("rejects unknown or inconsistent signed checkpoint results", async t => {
  const result = { ...audit };
  t.mock.method(globalThis, "fetch", async url => Response.json(url.includes("overview") ? overview : result));
  for (const change of [{ status: "ok" }, { sequence: 5 }, { sequence: 0 }, { signed_at: "invalid" }]) {
    result.checkpoint = { status: "verified", sequence: 3, signed_at: "2026-01-01T00:00:00Z", ...change };
    await assert.rejects(readSecurityReport(session), /inconsistent checkpoint/);
  }
});
