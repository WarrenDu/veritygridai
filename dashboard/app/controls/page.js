"use client";

import { useState } from "react";
import { OperatorHeader } from "../operator";
import { readControls, setExecutionPaused } from "./api.mjs";

const timestamp = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export default function EmergencyControls() {
  const [session, setSession] = useState(null);
  const [control, setControl] = useState(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [stale, setStale] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function run(operation) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await operation();
      setStale(false);
    } catch (failure) {
      setStale(true);
      setError(failure instanceof TypeError ? "Could not reach the gateway." : failure.message);
    } finally {
      setBusy(false);
    }
  }

  function connect(event) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const connection = { organization: fields.get("organization").trim(), token: fields.get("token").trim() };
    if (!connection.organization || !connection.token) {
      setError("Enter an organization ID and admin token.");
      return;
    }
    run(async () => {
      setControl(await readControls(connection));
      setSession(connection);
    });
  }

  function changeExecution(event) {
    event.preventDefault();
    if (!reason.trim()) {
      setError("Enter a reason for this change.");
      return;
    }
    const pause = !control.execution_paused;
    const action = pause ? "Pause" : "Resume";
    if (!window.confirm(`${action} protected execution for ${session.organization}?`)) return;
    run(async () => {
      const updated = await setExecutionPaused(session, pause, reason);
      setControl(updated);
      setReason("");
      setNotice(updated.execution_paused ? "Protected execution is paused." : "Protected execution has resumed.");
    });
  }

  function disconnect() {
    setSession(null);
    setControl(null);
    setReason("");
    setError("");
    setNotice("");
  }

  return <>
    <OperatorHeader section="controls" session={session} busy={busy} onDisconnect={disconnect} />
    <main className="shell">
      <div className="intro"><h1>Emergency controls</h1><p>Pause or resume protected execution across your organization.</p></div>
      {!session ? <form className="panel connection" method="post" onSubmit={connect}>
        <h2>Connect as an administrator</h2>
        <label>Organization ID<input name="organization" defaultValue="demo-org" required /></label>
        <label>Admin token<input name="token" type="password" autoComplete="off" required /></label>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary" disabled={busy}>{busy ? "Connecting…" : "Load controls"}</button>
      </form> : <>
        {error && <p className="error" role="alert">{error}{stale && " Refresh before changing execution again."}</p>}
        {notice && <p className="notice" role="status">{notice}</p>}
        <div className="workspace">
          <section className="panel detail control-card">
            <div className="detail-heading"><h2>Execution status</h2>
              <span className={`badge ${stale ? "" : control.execution_paused ? "rejected" : "approved"}`}>
                {stale ? "Status unconfirmed" : control.execution_paused ? "Paused" : "Enabled"}
              </span>
            </div>
            <p className="muted">{stale ? "Last confirmed information is shown below." : control.execution_paused
              ? "The gateway is blocking new protected actions." : "The gateway evaluates new protected actions under their configured policies."}</p>
            <dl>
              <dt>Control version</dt><dd>{control.version}</dd>
              <dt>Last updated</dt><dd>{timestamp.format(new Date(control.updated_at))}</dd>
              <dt>Operator</dt><dd>{control.operator_id ?? "—"}</dd>
              <dt>Reason</dt><dd>{control.reason ?? "—"}</dd>
            </dl>
            <button disabled={busy} onClick={() => run(async () => setControl(await readControls(session)))}>
              {busy ? "Working…" : "Refresh status"}
            </button>
          </section>
          <form className="panel detail stack" method="post" onSubmit={changeExecution}>
            <h2>{control.execution_paused ? "Resume execution" : "Pause execution"}</h2>
            <p className="muted">Changing execution status invalidates outstanding approvals from the previous control version.</p>
            <label>Reason for change
              <textarea rows={4} maxLength={1000} required value={reason} disabled={busy || stale}
                onChange={(event) => setReason(event.target.value)} />
            </label>
            <button className={control.execution_paused ? "primary" : "danger"} disabled={busy || stale}>
              {control.execution_paused ? "Resume protected execution" : "Pause protected execution"}
            </button>
          </form>
        </div>
      </>}
    </main>
  </>;
}
