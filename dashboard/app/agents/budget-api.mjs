import { gatewayRequest } from "../gateway.mjs";

export function readBudget(session, agentId) {
  return gatewayRequest(session, `agents/${encodeURIComponent(agentId)}/budget`);
}

export function budgetUtilization({ spent, limit }) {
  if (limit === null) return null;
  return Math.min(100, Number(spent) / Number(limit) * 100);
}
