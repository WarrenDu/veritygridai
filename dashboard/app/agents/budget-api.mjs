import { gatewayRequest } from "../gateway.mjs";

export function readBudget(session, agentId) {
  return gatewayRequest(session, `agents/${encodeURIComponent(agentId)}/budget`);
}

export function budgetUtilization({ spent, reserved = "0", limit }) {
  if (limit === null) return null;
  return Math.min(100, (Number(spent) + Number(reserved)) / Number(limit) * 100);
}
