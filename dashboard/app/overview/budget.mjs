import { gatewayRequest } from "../gateway.mjs";

function limit(value) {
  if (value === null) return null;
  const text = value.trim();
  if (!/^(0|[1-9]\d{0,15})(\.\d{1,2})?$/.test(text) || !/[1-9]/.test(text)) {
    throw new Error("Enter a positive USD limit with up to two decimal places, or select No limit.");
  }
  return text;
}

export function budgetChange(daily, monthly, reason, version) {
  if (!Number.isSafeInteger(version) || version < 1) throw new Error("Refresh to load the latest limits.");
  if (!reason.trim()) throw new Error("Enter a reason for the audit history.");
  return { daily_limit: limit(daily), monthly_limit: limit(monthly), reason: reason.trim(), expected_version: version };
}

export function saveBudget(session, change) {
  return gatewayRequest(session, `organizations/${encodeURIComponent(session.organization)}/budget`,
    { method: "PUT", body: change, organizationInPath: true });
}

export const pageSize = 10;

export async function readHolds(session, offset, agentId) {
  const query = { limit: pageSize + 1, offset };
  if (agentId !== undefined) query.agent_id = agentId;
  const rows = await gatewayRequest(session, "refund-holds", { query });
  if (!Array.isArray(rows) || rows.length > pageSize + 1 || rows.some(row =>
    (agentId !== undefined && row?.agent_id !== agentId) ||
    !Number.isFinite(Date.parse(row?.reserved_at)) ||
    !["operation_id", "agent_id", "order_id", "amount"].every(key => typeof row[key] === "string")
  )) throw new Error("Unexpected refund holds response. Check the gateway version and refresh.");
  return rows;
}
