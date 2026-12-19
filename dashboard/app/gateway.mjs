export async function gatewayRequest(session, path, options = {}) {
  const { query, body, method = "GET", organizationInPath = false } = options;
  const params = new URLSearchParams({
    ...(organizationInPath ? {} : { organization_id: session.organization }),
    ...query,
  }).toString();
  const response = await fetch(`/api/${path}${params ? `?${params}` : ""}`, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
    headers: { Authorization: `Bearer ${session.token}`, "Content-Type": "application/json" },
  });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    if (response.status === 401) throw new Error("The admin token was rejected for this organization. Check the organization ID and copy a fresh admin token.");
    if (typeof detail === "string") throw new Error(detail);
    if (Array.isArray(detail)) {
      throw new Error(detail.map(({ loc, msg }) => `${loc.slice(1).join(".")}: ${msg}`).join("; "));
    }
    throw new Error(`The gateway could not complete the request (HTTP ${response.status}).`);
  }
  return response.json();
}
