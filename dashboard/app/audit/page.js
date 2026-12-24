"use client";

import { useState } from "react";
import { ConnectionForm, OperatorHeader } from "../operator";
import { readAuditPage, verifyAuditChain } from "./api.mjs";

const timestamp = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const eventNames = {
  verification: "Policy decision",
  tool_executed: "Tool executed",
  tool_registration_changed: "Tool registration changed",
  downstream_refund_reserved: "Downstream refund reserved",
  execution_blocked: "Execution blocked",
  approval_requested: "Approval requested",
  approval_approved: "Approval granted",
  approval_consumed: "Approval consumed",
  approval_rejected: "Approval rejected",
  agent_registered: "Agent registered",
  agent_credential_rotated: "Credential rotated",
  agent_disabled: "Agent disabled",
  policy_published: "Policy published",
  organization_refund_budget_changed: "Shared refund budget changed",
  organization_execution_control_changed: "Execution controls changed",
};

function eventName(event) {
  if (Object.hasOwn(eventNames, event)) return eventNames[event];
  return typeof event === "string" ? event.replaceAll("_", " ") : "Audit event";
}

function GrantDetails({ label, grant }) {
  if (grant === null) return <><dt>{label}</dt><dd>Legacy credential with no stored grant</dd></>;
  if (!Array.isArray(grant?.scopes) || !grant.scopes.every(scope => typeof scope === "string") ||
      !Number.isFinite(Date.parse(grant.expires_at))) {
    return <><dt>{label}</dt><dd>Grant details unavailable</dd></>;
  }
  return <>
    <dt>{label}</dt><dd>{grant.scopes.join(", ")}</dd>
    <dt>Expiration</dt><dd><time dateTime={grant.expires_at}>{new Date(grant.expires_at).toUTCString()}</time></dd>
  </>;
}

function CredentialChange({ payload }) {
  const rotated = payload.event === "agent_credential_rotated";
  if (!rotated && payload.event !== "agent_registered") return null;
  return <section aria-label="Credential change">
    <h3>Credential change</h3>
    <dl>
      <dt>Agent</dt><dd>{payload.agent_id}</dd>
      {rotated && <GrantDetails label="Previous scopes" grant={payload.previous_grant} />}
      <GrantDetails label="Issued scopes" grant={payload.grant} />
    </dl>
  </section>;
}

export default function AuditHistory() {
  const [session, setSession] = useState(null);
  const [page, setPage] = useState({ records: [], nextCursor: null });
  const [cursors, setCursors] = useState([0]);
  const [event, setEvent] = useState("");
  const [selected, setSelected] = useState(null);
  const [integrity, setIntegrity] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function run(operation) {
    setBusy(true);
    setError("");
    try {
      await operation();
    } catch (failure) {
      setError(failure instanceof TypeError ? "Could not reach the gateway." : failure.message);
    } finally {
      setBusy(false);
    }
  }

  async function load(connection, nextCursors, nextEvent) {
    const result = await readAuditPage(connection, nextCursors.at(-1), nextEvent);
    setPage(result);
    setCursors(nextCursors);
    setEvent(nextEvent);
    setSelected(null);
    setIntegrity(null);
  }

  function connect(connection) {
    run(async () => {
      await load(connection, [0], "");
      setSession(connection);
    });
  }

  function checkChain() {
    setIntegrity(null);
    run(async () => setIntegrity(await verifyAuditChain(session)));
  }

  function disconnect() {
    setSession(null);
    setPage({ records: [], nextCursor: null });
    setSelected(null);
    setIntegrity(null);
    setError("");
  }

  return <>
    <OperatorHeader section="audit" session={session} busy={busy} onDisconnect={disconnect} />
    <main id="main" tabIndex={-1} className="shell">
      <div className="intro"><h1>Audit history</h1><p>Inspect recorded policy decisions, tool executions, and operator actions.</p></div>
      {!session ? <ConnectionForm action="Load audit history" busy={busy} error={error} onConnect={connect} /> : <>
        <div className="toolbar audit-toolbar">
          <label>Event type<select value={event} disabled={busy}
            onChange={(change) => run(() => load(session, [0], change.target.value))}>
            <option value="">All events</option>
            {Object.entries(eventNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
          <div className="audit-actions">
            <button disabled={busy} onClick={() => run(() => load(session, cursors, event))}>Refresh</button>
            <button className="primary" disabled={busy} onClick={checkChain}>Verify audit chain</button>
          </div>
        </div>
        {error && <p className="error" role="alert">{error}</p>}
        {integrity && <p className={integrity.valid ? "notice" : "error"} role="status">
          {integrity.valid ? "Stored audit chain verified." : "Stored audit chain failed verification."}
        </p>}
        <div className="workspace">
          <section className="panel" aria-label="Audit records">
            {page.records.length ? <div className="table-scroll"><table>
              <thead><tr><th scope="col">Sequence</th><th scope="col">Event</th><th scope="col">Recorded</th></tr></thead>
              <tbody>{page.records.map((record) => <tr key={record.id} data-selected={selected?.id === record.id}>
                <td className="amount">#{record.sequence}</td>
                <td><button className="row-link" onClick={() => setSelected(record)}
                  aria-pressed={selected?.id === record.id}
                  aria-label={`Inspect event ${record.sequence}, ${eventName(record.payload.event)}`}>
                  {eventName(record.payload.event)}
                </button>{record.payload.decision && <small>{record.payload.decision}</small>}</td>
                <td><time dateTime={record.created_at}>{timestamp.format(new Date(record.created_at))}</time></td>
              </tr>)}</tbody>
            </table></div> : <div className="empty"><h2>{event ? "No matching events" : "No audit records"}</h2></div>}
            {(cursors.length > 1 || page.nextCursor !== null) && <div className="pagination">
              <button disabled={busy || cursors.length === 1}
                onClick={() => run(() => load(session, cursors.slice(0, -1), event))}>Previous</button>
              <span>Page {cursors.length}</span>
              <button disabled={busy || page.nextCursor === null}
                onClick={() => run(() => load(session, [...cursors, page.nextCursor], event))}>Next</button>
            </div>}
          </section>
          <section className="panel detail audit-detail" aria-label="Audit record details">
            {selected ? <>
              <div className="detail-heading"><h2>{eventName(selected.payload.event)}</h2><span className="badge">#{selected.sequence}</span></div>
              <dl>
                <dt>Record ID</dt><dd>{selected.id}</dd>
                <dt>Recorded</dt><dd>{timestamp.format(new Date(selected.created_at))}</dd>
                <dt>Operator</dt><dd>{selected.payload.operator_id ?? "—"}</dd>
                <dt>Previous hash</dt><dd className="hash">{selected.previous_hash}</dd>
                <dt>Record hash</dt><dd className="hash">{selected.record_hash}</dd>
              </dl>
              <CredentialChange payload={selected.payload} />
              <h3>Event payload</h3>
              <pre>{JSON.stringify(selected.payload, null, 2)}</pre>
            </> : <div className="detail-empty"><h2>Record details</h2><p>Select an event to see its stored payload and hashes.</p></div>}
          </section>
        </div>
      </>}
    </main>
  </>;
}
