"use client";

import { useState } from "react";
import { gatewayRequest } from "../gateway.mjs";
import { ConnectionForm, OperatorHeader } from "../operator";
import BudgetSummary from "./budget-summary";
import CredentialStatus from "./credential-status";
import AgentActivity from "./agent-activity";
import { RefundHolds } from "../overview/refunds";
import PolicyEditor from "./policy-editor";

const pageSize = 20;
const accessLevels = [
  ["verify,execute", "Verify and execute"],
  ["simulate", "Simulation only"],
  ["verify", "Verify only"],
  ["execute", "Execute only"],
  ["simulate,execute", "Simulate and execute"],
];

function CredentialFields({ rotating = false, busy }) {
  return <fieldset className="credential-options" disabled={busy}>
    <legend>{rotating ? "Replacement credential" : "Credential settings"}</legend>
    <label>Credential access
      <select name="access" required defaultValue={rotating ? "" : "verify,execute"}>
        {rotating && <option value="" disabled>Choose access</option>}
        {accessLevels.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
    </label>
    <p className="muted">Verify includes simulations and records advisory decisions. Execute permits order reads and refunds subject to policy.</p>
    <label>Lifetime in hours
      <input name="hours" type="number" required min="1" max="720" step="1" defaultValue="24" />
    </label>
  </fieldset>;
}

function credentialOptions(fields) {
  return { scopes: fields.get("access").split(","), expires_in_hours: Number(fields.get("hours")) };
}

export default function AgentsPage() {
  const [session, setSession] = useState(null);
  const [agents, setAgents] = useState([]);
  const [offset, setOffset] = useState(0);
  const [credentialFilter, setCredentialFilter] = useState("");
  const [selected, setSelected] = useState(null);
  const [credential, setCredential] = useState("");
  const [registering, setRegistering] = useState(false);
  const [rotating, setRotating] = useState(false);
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

  async function loadAgents(connection, start, filter = credentialFilter) {
    const query = { offset: start, limit: pageSize + 1 };
    if (filter) query.credential_status = filter;
    const page = await gatewayRequest(connection, "agents", { query });
    setAgents(page);
    setOffset(start);
    setCredentialFilter(filter);
  }

  function connect(connection) {
    run(async () => {
      await loadAgents(connection, 0);
      setSession(connection);
    });
  }

  function choose(agent) {
    setCredential("");
    setRegistering(false);
    setRotating(false);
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
        body: {
          organization_id: session.organization, name, credential: fields.get("credential"),
          credential_options: credentialOptions(fields),
        },
      });
      form.reset();
      choose(agent);
      setNotice("Agent registered. Publish a policy to authorize its tools.");
      await loadAgents(session, 0, "");
    });
  }

  function rotate(event) {
    event.preventDefault();
    changeAgent("rotate", credentialOptions(new FormData(event.currentTarget)));
  }

  function changeAgent(action, options) {
    const prompt = action === "rotate"
      ? `Replace the credential for ${selected.name} (${selected.id})? Its current credential will stop working. New scopes: ${options.scopes.join(", ")}. Lifetime: ${options.expires_in_hours} h.`
      : "Disable this agent? It will lose access to protected tools.";
    if (!window.confirm(prompt)) return;
    run(async () => {
      const updated = await gatewayRequest(session, `agents/${encodeURIComponent(selected.id)}/${action}`, {
        method: "POST", body: options,
      });
      const { credential: replacement, ...agent } = updated;
      setSelected(agent);
      setRotating(false);
      setCredential(replacement ?? "");
      setAgents((current) => current.map((row) => row.id === agent.id ? agent : row));
      setNotice(action === "rotate" ? "Credential rotated." : "Agent disabled.");
      if (credentialFilter) await loadAgents(session, 0);
    });
  }

  function disconnect() {
    choose(null);
    setSession(null);
    setAgents([]);
    setCredentialFilter("");
  }

  return <>
    <OperatorHeader section="agents" session={session} busy={busy} onDisconnect={disconnect} />
    <main id="main" tabIndex={-1} className="shell">
      <div className="intro"><h1>Agents &amp; policies</h1><p>Manage agent access and the rules that govern protected actions.</p></div>
      {!session ? <ConnectionForm action="Load agents" busy={busy} error={error} onConnect={connect} /> : <>
        <div className="toolbar">
          <button disabled={busy} onClick={() => run(() => loadAgents(session, offset))}>Refresh agents</button>
          <button className="primary" disabled={busy} onClick={() => { choose(null); setRegistering(true); }}>Register agent</button>
        </div>
        {error && <p className="error" role="alert">{error}</p>}
        {notice && <p className="notice" role="status">{notice}</p>}
        <div className="workspace agent-workspace">
          <section className="panel" aria-label="Agents">
            <label className="agent-filter">Credential filter
              <select disabled={busy} value={credentialFilter}
                onChange={event => run(() => loadAgents(session, 0, event.target.value))}>
                <option value="">All agents</option>
                <option value="expired">Expired</option>
                <option value="expiring">Expires within 24 hours</option>
                <option value="legacy">Legacy (no grant)</option>
              </select>
            </label>
            {credentialFilter && <p className="muted">Only active agents are listed. Select an agent to check its credential.</p>}
            {agents.length ? <table><thead><tr><th scope="col">Agent</th><th scope="col">Status</th></tr></thead>
              <tbody>{agents.slice(0, pageSize).map((agent) => <tr key={agent.id} data-selected={selected?.id === agent.id}>
                <td><button className="row-link" disabled={busy} aria-pressed={selected?.id === agent.id}
                  onClick={() => choose(agent)}>{agent.name}</button><small>{agent.id}</small></td>
                <td><span className={`badge ${agent.active ? "approved" : "rejected"}`}>{agent.active ? "Active" : "Disabled"}</span></td>
              </tr>)}</tbody></table> : <div className="empty"><h2>{credentialFilter ? "No matching agents" : "No agents found"}</h2></div>}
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
              <CredentialFields busy={busy} />
              <div className="review-actions">
                <button type="button" disabled={busy} onClick={() => setRegistering(false)}>Cancel</button>
                <button className="primary" disabled={busy}>Register</button>
              </div>
            </form> : selected ? <>
              <h2>{selected.name}</h2><p className="agent-id">{selected.id}</p>
              {rotating ? <form className="stack" method="post" onSubmit={rotate}>
                <CredentialFields rotating busy={busy} />
                <div className="review-actions agent-actions">
                  <button type="button" disabled={busy} onClick={() => setRotating(false)}>Cancel</button>
                  <button className="primary" disabled={busy}>Confirm rotation</button>
                </div>
              </form> : <div className="review-actions agent-actions">
                <button disabled={busy || !selected.active} onClick={() => setRotating(true)}>Rotate credential</button>
                <button className="danger" disabled={busy || !selected.active} onClick={() => changeAgent("disable")}>Disable agent</button>
              </div>}
              {credential && <div className="credential">
                <label>New credential<input value={credential} readOnly onFocus={(event) => event.target.select()} /></label>
                <p>Save this credential before leaving this agent.</p>
                <button onClick={() => setCredential("")}>Hide credential</button>
              </div>}
              <CredentialStatus session={session} agent={selected} />
              <AgentActivity key={selected.id} session={session} agent={selected} />
              <BudgetSummary key={`budget-${selected.id}`} session={session} agentId={selected.id} policyRevision={budgetRevision} />
              <RefundHolds key={`holds-${selected.id}`} session={session} agentId={selected.id} />
              <PolicyEditor key={`policy-${selected.id}`} session={session} agent={selected} agentBusy={busy}
                onPublished={() => setBudgetRevision((revision) => revision + 1)} />
            </> : <div className="detail-empty"><h2>Agent details</h2><p>Select an agent to manage credentials and policy versions.</p></div>}
          </section>
        </div>
      </>}
    </main>
  </>;
}
