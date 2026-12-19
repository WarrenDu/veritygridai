import test from "node:test";
import assert from "node:assert/strict";
import { connectionIssue } from "../app/connection.mjs";

test("accepts opaque operator credentials without enforcing demo-only formatting", () => {
  assert.equal(connectionIssue("demo-org", "a".repeat(64)), null);
  assert.equal(connectionIssue("tenant-2", "opaque.ver-1_token"), null);
});

test("blocks misplaced credentials before constructing organization URLs", () => {
  for (const value of ["a".repeat(64), "sk_test_example", "Bearer example"]) {
    const issue = connectionIssue(value, "any");
    assert.equal(issue.field, "organization");
    assert.ok(!issue.message.includes(value));
  }
});

test("rejects pasted commands and Stripe credentials without repeating the input", () => {
  for (const value of ["Bearer example", "PS C:>", "wsl.exe -d Ubuntu", '"example"', "sk_live_example", "pk_test_example", "whsec_example"]) {
    const issue = connectionIssue("demo-org", value);
    assert.equal(issue.field, "token");
    assert.ok(!issue.message.includes(value));
  }
  assert.equal(connectionIssue("", "value").field, "organization");
  assert.equal(connectionIssue("demo-org", "").field, "token");
});

test("organization IDs follow the gateway operator identity rules", () => {
  for (const id of [".", "..", "org/a", "org?x", "org name", "x".repeat(37)]) {
    assert.equal(connectionIssue(id, "token").field, "organization");
  }
  for (const id of ["1", "org.A_b-1", "x".repeat(36)]) {
    assert.equal(connectionIssue(id, "token"), null);
  }
});
