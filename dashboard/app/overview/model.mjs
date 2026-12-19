import { gatewayRequest } from "../gateway.mjs";

export function readOverview(session, days) {
  return gatewayRequest(session, `organizations/${encodeURIComponent(session.organization)}/overview`,
    { organizationInPath: true, query: { days } });
}

export const initial = { busy: false, error: "", data: null, days: 7 };

export function transition(state, action) {
  switch (action.type) {
    case "load": return { ...state, busy: true, error: "" };
    case "success": return { ...initial, data: action.data, days: action.days };
    case "failure": return { ...state, busy: false, error: action.error };
    case "disconnect": return initial;
    default: throw new Error("Unknown overview action");
  }
}

export function summarize(activity) {
  const summary = { total: 0, allowed: 0, blocked: 0, review: 0, peak: 0 };
  for (const { allowed, blocked, review } of activity) {
    const count = allowed + blocked + review;
    summary.allowed += allowed;
    summary.blocked += blocked;
    summary.review += review;
    summary.total += count;
    summary.peak = Math.max(summary.peak, count);
  }
  return summary;
}
