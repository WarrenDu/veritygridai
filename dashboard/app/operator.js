import Link from "next/link";

export async function gatewayRequest(session, path, options = {}) {
  const { query, body, method = "GET" } = options;
  const params = new URLSearchParams({ organization_id: session.organization, ...query });
  const response = await fetch(`/api/${path}?${params}`, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
    headers: { Authorization: `Bearer ${session.token}`, "Content-Type": "application/json" },
  });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    if (response.status === 401) throw new Error("The admin token was rejected for this organization.");
    if (typeof detail === "string") throw new Error(detail);
    if (Array.isArray(detail)) {
      throw new Error(detail.map(({ loc, msg }) => `${loc.slice(1).join(".")}: ${msg}`).join("; "));
    }
    throw new Error(`The gateway could not complete the request (HTTP ${response.status}).`);
  }
  return response.json();
}

export function OperatorHeader({ section, session, busy, onDisconnect }) {
  return <header className="top"><div className="shell top-inner">
    <div className="brand"><span className="brand-mark" aria-hidden="true">V</span>VerityGrid</div>
    <nav className="operator-nav" aria-label="Operator console">
      <Link href="/" aria-current={section === "approvals" ? "page" : undefined}>Approvals</Link>
      <Link href="/agents" aria-current={section === "agents" ? "page" : undefined}>Agents &amp; policies</Link>
    </nav>
    {session && <div className="top-actions"><span className="organization">{session.organization}</span>
      <button className="quiet" onClick={onDisconnect} disabled={busy}>Disconnect</button>
    </div>}
  </div></header>;
}
