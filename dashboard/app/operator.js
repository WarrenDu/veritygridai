import { useEffect, useRef, useState } from "react";
import { connectionIssue } from "./connection.mjs";
import Link from "next/link";

const sections = [
  ["overview", "/overview", "Overview", "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z"],
  ["approvals", "/", "Approvals", "M4 4h16v16H4z M8 12l3 3 5-6"],
  ["agents", "/agents", "Agents & policies", "M4 7h16v13H4z M12 3v4 M9 12v2 M15 12v2 M1 12h3 M20 12h3"],
  ["tools", "/tools", "Tools", "M4 5h16 M4 12h16 M4 19h16 M8 2v6 M16 9v6 M10 16v6"],
  ["security", "/security", "Security center", "M12 2l9 4v6q0 6-9 10-9-4-9-10V6z M8 12l3 3 5-6"],
  ["audit", "/audit", "Audit history", "M3 12a9 9 0 1 0 3-6.7L3 8 M3 3v5h5 M12 7v5l4 2"],
  ["evaluations", "/evaluations", "Evaluations", "M3 3v18h18 M8 16v-5 M13 16V5 M18 16V8"],
  ["controls", "/controls", "Emergency controls", "M12 2l9 4v6q0 6-9 10-9-4-9-10V6z M12 8v5 M12 16v1"],
];

export function OperatorHeader({ section, session, busy, onDisconnect }) {
  const connected = useRef(false);
  useEffect(() => {
    if (session && !connected.current) document.getElementById("main")?.focus();
    if (!session && connected.current) document.getElementById("organization")?.focus();
    connected.current = Boolean(session);
  }, [session]);
  const title = sections.find(([id]) => id === section)[2];
  return <>
    <title>{title + " | VerityGrid"}</title>
    <a className="skip-link" href="#main">Skip to main content</a>
    <header className="top"><div className="shell top-inner">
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
    </div></header>
  </>;
}

export function ConnectionForm({ reviewer = false, action, busy, error, onConnect }) {
  const [issue, setIssue] = useState(null);
  const [editing, setEditing] = useState(false);
  const alert = useRef(null);
  const message = issue?.message || (!editing && error);
  const role = reviewer ? "Reviewer" : "Admin";
  const demoVariable = reviewer ? "VERITYGRID_DEMO_REVIEWER_TOKEN" : "VERITYGRID_DEMO_ADMIN_TOKEN";
  useEffect(() => {
    if (message && !busy) alert.current?.focus();
  }, [message, busy]);

  function submit(event) {
    event.preventDefault();
    if (busy) return;
    const fields = new FormData(event.currentTarget);
    const organization = fields.get("organization").trim();
    const token = fields.get("token").trim();
    const problem = connectionIssue(organization, token);
    setEditing(false);
    setIssue(problem);
    if (problem) {
      event.currentTarget.elements.namedItem(problem.field).value = "";
      return;
    }
    // Never leave a submitted token in the form after a failed attempt.
    event.currentTarget.elements.namedItem("token").value = "";
    onConnect({ organization, token });
  }

  return <div className="sign-in">
    <form className="panel connection" method="post" onSubmit={submit} aria-busy={busy}
      onInput={() => { setIssue(null); setEditing(true); }}>
      <h2>{reviewer ? "Connect as reviewer" : "Connect as administrator"}</h2>
      <label>Organization ID<input id="organization" name="organization" defaultValue="demo-org"
        autoComplete="off" spellCheck={false} required readOnly={busy} aria-invalid={issue?.field === "organization"} /></label>
      <label>{role} token<input name="token" type="password" autoComplete="off" required readOnly={busy}
        aria-describedby="token-help" aria-invalid={issue?.field === "token"} /></label>
      <p id="token-help">Paste your VerityGrid {role.toLowerCase()} token here. Keep it out of terminals and chat.</p>
      {message && <p ref={alert} tabIndex={-1} className="error" role="alert">
        {message}
      </p>}
      <button className="primary" disabled={busy}>{busy ? (action === "Run evaluation" ? "Running..." : "Connecting...") : action}</button>
    </form>
    <aside className="access-guide" aria-label="Access guide">
      <h2>Which token do I need?</h2>
      <p>{reviewer ? "Reviewers approve or reject requests in this queue." :
        "Administrators monitor activity, manage agents and set spending limits."}</p>
      <p>For the local demo, use <code>demo-org</code> and the value of <code>{demoVariable}</code> from your backend setup.
        For another organization, ask its operator for your assigned credentials.</p>
      <p>Each page asks you to connect separately. Disconnect before leaving a shared device.</p>
      <Link href={reviewer ? "/overview" : "/"}>{reviewer ? "Open the admin overview" : "Open the reviewer queue"}</Link>
    </aside>
  </div>;
}
