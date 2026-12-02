import { gatewayRequest } from "../gateway.mjs";

function controlRequest(session, action, options) {
  const organization = encodeURIComponent(session.organization);
  return gatewayRequest(session, `organizations/${organization}/${action}`, {
    ...options, organizationInPath: true,
  });
}

export function readControls(session) {
  return controlRequest(session, "controls");
}

export function setExecutionPaused(session, paused, reason) {
  return controlRequest(session, paused ? "pause" : "resume", {
    method: "POST", body: { reason: reason.trim() },
  });
}
