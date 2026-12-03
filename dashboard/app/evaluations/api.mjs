import { gatewayRequest } from "../gateway.mjs";

export function runRefundEvaluation(session) {
  return gatewayRequest(session, "evaluations/synthetic-refund", { method: "POST" });
}

export function filterScenarios(scenarios, { failedOnly, search }) {
  const query = search.trim().toLowerCase();
  return scenarios.filter(({ scenario, passed, expected, actual }) =>
    (!failedOnly || !passed) &&
    [scenario, expected.reason_code, actual.reason_code].some((value) => value.toLowerCase().includes(query)));
}
