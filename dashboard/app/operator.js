import Link from "next/link";

const sections = [
  ["overview", "/overview", "Overview", "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z"],
  ["approvals", "/", "Approvals", "M4 4h16v16H4z M8 12l3 3 5-6"],
  ["agents", "/agents", "Agents & policies", "M4 7h16v13H4z M12 3v4 M9 12v2 M15 12v2 M1 12h3 M20 12h3"],
  ["audit", "/audit", "Audit history", "M3 12a9 9 0 1 0 3-6.7L3 8 M3 3v5h5 M12 7v5l4 2"],
  ["evaluations", "/evaluations", "Evaluations", "M3 3v18h18 M8 16v-5 M13 16V5 M18 16V8"],
  ["controls", "/controls", "Emergency controls", "M12 2l9 4v6q0 6-9 10-9-4-9-10V6z M12 8v5 M12 16v1"],
];

export function OperatorHeader({ section, session, busy, onDisconnect }) {
  return <header className="top"><div className="shell top-inner">
    <div className="brand"><span className="brand-mark" aria-hidden="true">V</span>VerityGrid</div>
    <nav className="operator-nav" aria-label="Operator console">
      {sections.map(([id, href, label, path]) => <Link key={id} href={href} aria-current={section === id ? "page" : undefined}>
        <svg aria-hidden="true" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
          strokeWidth="1.7" strokeLinejoin="round" strokeLinecap="round"><path d={path} /></svg>{label}
      </Link>)}
    </nav>
    {session && <div className="top-actions"><span className="organization">{session.organization}</span>
      <button className="quiet" onClick={onDisconnect} disabled={busy}>Disconnect</button>
    </div>}
  </div></header>;
}
