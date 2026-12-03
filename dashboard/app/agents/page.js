"use client";

import { useState } from "react";
import { gatewayRequest } from "../gateway.mjs";
import { OperatorHeader } from "../operator";
import BudgetSummary from "./budget-summary";
import PolicyEditor from "./policy-editor";

const pageSize = 20;

export default function AgentsPage() {
  const [session, setSession] = useState(null);
  const [agents, setAgents] = useState([]);
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState(null);
  const [credential, setCredential] = useState("");
  const [registering, setRegistering] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [budgetRevision, setBudgetRevision] = useState(0);

  async function run(task) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await task();
    } catch (failure) {
      setError(failure instanceof TypeError ? "Could not connect to the gateway. Check that it is running." : failure.message);
    } finally {
      setBusy(false);
    }
  }

  async function loadAgents(connection, start) {
    const page = await gatewayRequest(connection, "agents", { query: { offset: start, limit: pageSize + 1 } });
    setAgents(page);
    setOffset(start);
  }

  function connect(event) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const connection = { organization: fields.get("organization").trim(), token: fields.get("token").trim() };
    run(async () => {
      if (!connection.organization || !connection.token) throw new Error("Enter an organization ID and admin token.");
      await loadAgents(connection, 0);
      setSession(connection);
    });
  }

  function choose(agent) {
    setCredential("");
    setRegistering(false);
    setError("");
    setNotice("");
    setSelected(agent);
  }

  function register(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    run(async () => {
      const name = fields.get("name").trim();
      if (!name) throw new Error("Enter an agent name.");
      const agent = await gatewayRequest(session, "agents", {
        method: "POST",
        body: { organization_id: session.organization, name, credential: fields.get("credential") },
      });
      form.reset();
      choose(agent);
      setNotice("Agent registered. Publish a policy to authorize its tools.");
      await loadAgents(session, 0);
    });
  }

  function changeAgent(action) {
    const prompt = action === "rotate"
      ? "Replace this agent’s credential? Its current credential will stop working."
      : "Disable this agent? It will lose access to protected tools.";
    if (!window.confirm(prompt)) return;
    run(async () => {
      const updated = await gatewayRequest(session, `agents/${encodeURIComponent(selected.id)}/${action}`, { method: "POST" });
      const { credential: replacement, ...agent } = updated;
      setSelected(agent);
      setCredential(replacement ?? "");
      setAgents((current) => current.map((row) => row.id === agent.id ? agent : row));
      setNotice(action === "rotate" ? "Credential rotated." : "Agent disabled.");
    });
  }

  function disconnect() {
    choose(null);
    setSession(null);
    setAgents([]);
  }

  return <>
    <OperatorHeader section="agents" session={session} busy={busy} onDisconnect={disconnect} />
    <main className="shell">
      <div className="intro"><h1>Agents &amp; policies</h1><p>Manage agent access and the rules that govern protected actions.</p></div>
      {!session ? <form className="panel connection" method="post" onSubmit={connect}>
        <h2>Connect as an administrator</h2>
        <label>Organization ID<input name="organization" defaultValue="demo-org" required /></label>
        <label>Admin token<input name="token" type="password" autoComplete="off" required /></label>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary" disabled={busy}>{busy ? "Connecting…" : "Load agents"}</button>
      </form> : <>
        <div className="toolbar">
          <button disabled={busy} onClick={() => run(() => loadAgents(session, offset))}>Refresh agents</button>
          <button className="primary" disabled={busy} onClick={() => { choose(null); setRegistering(true); }}>Register agent</button>
        </div>
        {error && <p className="error" role="alert">{error}</p>}
        {notice && <p className="notice" role="status">{notice}</p>}
        <div className="workspace agent-workspace">
          <section className="panel" aria-label="Agents">
            {agents.length ? <table><thead><tr><th scope="col">Agent</th><th scope="col">Status</th></tr></thead>
              <tbody>{agents.slice(0, pageSize).map((agent) => <tr key={agent.id} data-selected={selected?.id === agent.id}>
                <td><button className="row-link" disabled={busy} aria-pressed={selected?.id === agent.id}
                  onClick={() => choose(agent)}>{agent.name}</button><small>{agent.id}</small></td>
                <td><span className={`badge ${agent.active ? "approved" : "rejected"}`}>{agent.active ? "Active" : "Disabled"}</span></td>
              </tr>)}</tbody></table> : <div className="empty"><h2>No agents found</h2></div>}
            {(offset > 0 || agents.length > pageSize) && <div className="pagination">
              <button disabled={busy || offset === 0} onClick={() => run(() => loadAgents(session, offset - pageSize))}>Previous</button>
              <span>Page {offset / pageSize + 1}</span>
              <button disabled={busy || agents.length <= pageSize} onClick={() => run(() => loadAgents(session, offset + pageSize))}>Next</button>
            </div>}
          </section>
          <section className="panel detail" aria-label="Agent details">
            {registering ? <form className="stack" method="post" onSubmit={register}>
              <h2>Register an agent</h2>
              <label>Agent name<input name="name" required /></label>
              <label>Initial credential<input name="credential" type="password" autoComplete="new-password" minLength={16} required /></label>
              <div className="review-actions">
                <button type="button" disabled={busy} onClick={() => setRegistering(false)}>Cancel</button>
                <button className="primary" disabled={busy}>Register</button>
              </div>
            </form> : selected ? <>
              <h2>{selected.name}</h2><p className="agent-id">{selected.id}</p>
              <div className="review-actions agent-actions">
                <button disabled={busy || !selected.active} onClick={() => changeAgent("rotate")}>Rotate credential</button>
                <button className="danger" disabled={busy || !selected.active} onClick={() => changeAgent("disable")}>Disable agent</button>
              </div>
              {credential && <div className="credential">
                <label>New credential<input value={credential} readOnly onFocus={(event) => event.target.select()} /></label>
                <p>Save this credential before leaving this agent.</p>
                <button onClick={() => setCredential("")}>Hide credential</button>
              </div>}
              <BudgetSummary key={`budget-${selected.id}`} session={session} agentId={selected.id} policyRevision={budgetRevision} />
              <PolicyEditor key={`policy-${selected.id}`} session={session} agent={selected} agentBusy={busy}
                onPublished={() => setBudgetRevision((revision) => revision + 1)} />
            </> : <div className="detail-empty"><h2>Agent details</h2><p>Select an agent to manage credentials and policy versions.</p></div>}
          </section>
        </div>
      </>}
    </main>
  </>;
}
