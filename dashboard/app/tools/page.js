"use client";

import { useState } from "react";
import { ConnectionForm, OperatorHeader } from "../operator";
import { changeTool, readTools } from "./api.mjs";

export default function Tools() {
  const [session, setSession] = useState(null);
  const [snapshot, setSnapshot] = useState(null);
  const [editing, setEditing] = useState(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  function edit(id) {
    setEditing(id);
    setReason("");
    setNotice("");
  }

  async function load(connection, tool = null) {
    setBusy(true);
    setNotice("");
    try {
      const result = tool ? await changeTool(connection, tool, snapshot.version, reason) : await readTools(connection);
      setSession(connection);
      setSnapshot(result);
      setError("");
      edit(null);
      if (tool) setNotice(`${tool.name} is now ${tool.active ? "disabled" : "enabled"}.`);
    } catch (failure) {
      setError(failure instanceof TypeError ? "Could not confirm the gateway response." : failure.message);
    } finally {
      setBusy(false);
    }
  }

  function disconnect() {
    setSession(null);
    setSnapshot(null);
    edit(null);
    setError("");
  }

  return <>
    <OperatorHeader section="tools" session={session} busy={busy} onDisconnect={disconnect} />
    <main id="main" tabIndex={-1} className="shell">
      <div className="intro"><h1>Tools</h1>
        <p>Manage which registered tools agents can use. Each agent still needs policy permission.</p>
      </div>
      {!session ? <ConnectionForm action="Load tools" busy={busy} error={error} onConnect={load} /> : <>
        <div className="toolbar tool-summary">
          <span>{snapshot.tools.length} registered · Settings version {snapshot.version}</span>
          <button disabled={busy} onClick={() => load(session)}>Refresh</button>
        </div>
        {snapshot.execution_paused && <p className="reason">Execution is paused across this organization.</p>}
        {error && <p role="alert" className="error">{error} Refresh to confirm the current settings before editing.</p>}
        {notice && <p role="status" className="notice">{notice}</p>}
        {!snapshot.tools.length && <div className="panel empty"><h2>No registered tools</h2>
          <p>This organization has no tool registrations.</p></div>}
        <div className="tool-list">{snapshot.tools.map(tool => {
          const action = tool.active ? "Disable" : "Enable";
          return <section className="panel detail stack" key={tool.id} aria-label={tool.name}>
            <div className="detail-heading"><h2>{tool.name}</h2>
              <span className={`badge ${tool.active ? "approved" : "rejected"}`}>{tool.active ? "Enabled" : "Disabled"}</span>
            </div>
            <dl>
              <dt>Tool version</dt><dd>{tool.tool_version}</dd>
              <dt>Permission key</dt><dd><code>{tool.permission ?? "Unknown"}</code></dd>
              <dt>Side effect</dt><dd>{tool.side_effect ?? "Unknown"}</dd>
            </dl>
            {!tool.supported && <p className="reason">Unsupported version. The gateway blocks this tool.</p>}
            {editing === tool.id ? <form className="stack" onSubmit={event => {
              event.preventDefault();
              if (!busy && !error && reason.trim()) load(session, tool);
            }}>
              <p>{action} {tool.name} for {session.organization}? This invalidates all unused approvals in the organization.
                Existing reservations remain in place.</p>
              <label>Reason for change<textarea required maxLength={1000} rows={3} disabled={busy || !!error}
                value={reason} onChange={event => setReason(event.target.value)} /></label>
              <div className="review-actions">
                <button type="button" disabled={busy} onClick={() => edit(null)}>Cancel</button>
                <button className={tool.active ? "danger" : "primary"} disabled={busy || !!error || !reason.trim()}>
                  Confirm {action.toLowerCase()}
                </button>
              </div>
            </form> : <button className="tool-action" disabled={busy || !!error || editing !== null || (!tool.active && !tool.supported)}
              onClick={() => edit(tool.id)}>{action} tool</button>}
          </section>;
        })}</div>
      </>}
    </main>
  </>;
}
