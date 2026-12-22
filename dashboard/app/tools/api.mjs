import { gatewayRequest } from "../gateway.mjs";

async function requestTools(session, options = {}) {
  const result = await gatewayRequest(session, `organizations/${encodeURIComponent(session.organization)}/tools`, {
    ...options, organizationInPath: true,
  });
  if (result?.organization_id !== session.organization || !Number.isSafeInteger(result.version) ||
      result.version < 1 || typeof result.execution_paused !== "boolean" || !Array.isArray(result.tools) ||
      result.tools.some(tool => !tool || typeof tool.id !== "string" || typeof tool.name !== "string" ||
        typeof tool.active !== "boolean" || typeof tool.supported !== "boolean" || typeof tool.tool_version !== "string" ||
        (tool.supported && (tool.permission !== tool.name || typeof tool.side_effect !== "string")))) {
    throw new Error("The gateway returned inconsistent registration details.");
  }
  return result;
}

export function readTools(session) {
  return requestTools(session);
}

export function changeTool(session, tool, version, reason) {
  return requestTools(session, {
    method: "PUT",
    body: { registration_id: tool.id, tool_version: tool.tool_version, expected_version: version,
      active: !tool.active, reason: reason.trim() },
  });
}
