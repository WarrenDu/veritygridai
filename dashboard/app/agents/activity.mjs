import { gatewayRequest } from "../gateway.mjs";

const pageSize = 5;
const kinds = {
  verification: "Policy decision", execution: "Execution", approval: "Approval", credential: "Credential",
};
const credentialEvents = {
  agent_registered: "Agent registered", agent_credential_rotated: "Credential rotated", agent_disabled: "Agent disabled",
};

function activityItem(row) {
  if (!Object.hasOwn(kinds, row?.kind) || typeof row.id !== "string" || !row.id ||
      typeof row.outcome !== "string" || !row.outcome || typeof row.created_at !== "string" ||
      (row.tool_name !== null && typeof row.tool_name !== "string")) {
    throw new Error("Invalid activity record");
  }
  // SQLite timestamps can omit the offset on UTC records.
  const timestamp = /(?:Z|[+-]\d\d:\d\d)$/.test(row.created_at) ? row.created_at : row.created_at + "Z";
  if (!Number.isFinite(Date.parse(timestamp))) throw new Error("Invalid activity timestamp");
  const outcome = row.kind === "credential" && Object.hasOwn(credentialEvents, row.outcome)
    ? credentialEvents[row.outcome] : row.outcome;
  return { id: row.id, kind: kinds[row.kind], outcome, tool: row.tool_name, timestamp };
}

export async function readActivity(session, agentId, page, { kind, tool } = {}) {
  const query = { limit: pageSize + 1, offset: page * pageSize };
  if (kind) query.kind = kind;
  if (tool) query.tool_name = tool;
  const rows = await gatewayRequest(session, `agents/${encodeURIComponent(agentId)}/activity`, {
    query,
  });
  if (!Array.isArray(rows) || rows.length > pageSize + 1 ||
      rows.some(row => (kind && row?.kind !== kind) || (tool && row?.tool_name !== tool))) {
    throw new Error("Invalid activity page");
  }
  return { items: rows.slice(0, pageSize).map(activityItem), more: rows.length > pageSize };
}
