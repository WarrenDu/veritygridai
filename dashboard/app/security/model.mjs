import { verifyAuditChain } from "../audit/api.mjs";
import { readOverview } from "../overview/model.mjs";

function validCount(value) {
  return Number.isSafeInteger(value) && value >= 0;
}

function limit(value) {
  return value === null || (typeof value === "string" && /^\d+(\.\d+)?$/.test(value));
}

// Construct the downloadable report explicitly. Never serialize the session or raw responses.
export async function readSecurityReport(session) {
  const overview = await readOverview(session, 7);
  const audit = await verifyAuditChain(session);
  const { execution_paused, budget, active_agents, pending_approvals } = overview;
  if (audit.organization_id !== session.organization ||
      typeof audit.valid !== "boolean" ||
      (audit.valid ? !validCount(audit.verified_records) : audit.verified_records !== null) ||
      typeof execution_paused !== "boolean" || !validCount(active_agents) || !validCount(pending_approvals) ||
      !validCount(budget?.version) || budget.version < 1 || !Number.isFinite(Date.parse(budget.as_of)) ||
      !limit(budget.daily?.limit) || !limit(budget.monthly?.limit)) {
    throw new Error("The gateway returned incomplete or inconsistent security data.");
  }
  return {
    organization_id: session.organization,
    checked_at: new Date().toISOString(),
    controls_as_of: new Date(budget.as_of).toISOString(),
    control_version: budget.version,
    execution_paused,
    active_agents,
    pending_approvals,
    daily_limit_usd: budget.daily.limit,
    monthly_limit_usd: budget.monthly.limit,
    audit_status: !audit.valid ? "failed" : audit.verified_records === 0 ? "empty" : "verified",
    verified_records: audit.verified_records,
    scope: "Stored audit chain and organization settings only. External checkpoints and compliance were not assessed.",
  };
}
