import Link from "next/link";

export function OperatorHeader({ section, session, busy, onDisconnect }) {
  return <header className="top"><div className="shell top-inner">
    <div className="brand"><span className="brand-mark" aria-hidden="true">V</span>VerityGrid</div>
    <nav className="operator-nav" aria-label="Operator console">
      <Link href="/" aria-current={section === "approvals" ? "page" : undefined}>Approvals</Link>
      <Link href="/agents" aria-current={section === "agents" ? "page" : undefined}>Agents &amp; policies</Link>
      <Link href="/controls" aria-current={section === "controls" ? "page" : undefined}>Emergency controls</Link>
      <Link href="/audit" aria-current={section === "audit" ? "page" : undefined}>Audit history</Link>
      <Link href="/evaluations" aria-current={section === "evaluations" ? "page" : undefined}>Evaluations</Link>
    </nav>
    {session && <div className="top-actions"><span className="organization">{session.organization}</span>
      <button className="quiet" onClick={onDisconnect} disabled={busy}>Disconnect</button>
    </div>}
  </div></header>;
}
