"use client";

import Link from "next/link";
import { useState } from "react";
import { ConnectionForm, OperatorHeader } from "../operator";
import { readSecurityReport } from "./model.mjs";

function download(report) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "veritygrid-security-" + report.checked_at.replaceAll(":", "-") + ".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const money = value => value === null ? "No shared limit" : "$" + value;

function Checkpoint({ checkpoint }) {
  const failed = checkpoint.status === "failed";
  const messages = {
    not_configured: ["No checkpoint configured", "Ask the operator to configure an independently retained checkpoint and trusted public key."],
    unavailable: ["Checkpoint unavailable", "Check the verification files and configuration before relying on this history."],
    failed: ["Checkpoint verification failed", "Preserve the audit records and investigate the signature, organization, minimum sequence and stored history."],
    verified: ["Verified through record " + checkpoint.sequence, "Signed at " + checkpoint.signed_at],
  };
  const [title, description] = messages[checkpoint.status];
  return <section className={"panel integrity checkpoint " + checkpoint.status} aria-labelledby="checkpoint-heading">
    <h2 id="checkpoint-heading">Independent signed checkpoint</h2>
    <strong role={failed || checkpoint.status === "unavailable" ? "alert" : "status"}>{title}</strong>
    <p>{description}</p>
    {checkpoint.status === "verified" && <p>{checkpoint.later_records === null
      ? "Coverage of later records is unknown because the stored chain failed verification."
      : "Records after the signed checkpoint: " + checkpoint.later_records}</p>}
  </section>;
}

function Findings({ report }) {
  const failed = report.audit_status === "failed";
  const empty = report.audit_status === "empty";
  return <>
    <section className={"panel integrity " + report.audit_status} aria-labelledby="audit-heading">
      <h2 id="audit-heading">Stored audit chain</h2>
      <strong role={failed ? "alert" : "status"}>
        {failed ? "Verification failed" : empty ? "No audit records" : "Verified records: " + report.verified_records}
      </strong>
      <p>{failed ? "Preserve the records and investigate the discrepancy before relying on this history." :
        empty ? "There are no events to verify for this organization." :
        "The stored records passed the internal chain check. Signed checkpoint coverage is shown separately."}</p>
      <Link href="/audit">Inspect audit history</Link>
    </section>
    <Checkpoint checkpoint={report.checkpoint} />
    <div className="security-grid">
      <section className="panel">
        <h2>Execution controls</h2>
        <dl>
          <dt>Protected execution</dt><dd>{report.execution_paused ? "Paused" : "Enabled"}</dd>
          <dt>Active agents</dt><dd>{report.active_agents}</dd>
          <dt>Pending approvals</dt><dd>{report.pending_approvals}</dd>
        </dl>
        <Link href="/controls">Review emergency controls</Link>
      </section>
      <section className="panel">
        <h2>Shared refund limits</h2>
        <dl>
          <dt>Daily</dt><dd>{money(report.daily_limit_usd)}</dd>
          <dt>Monthly</dt><dd>{money(report.monthly_limit_usd)}</dd>
          <dt>Control version</dt><dd>{report.control_version}</dd>
        </dl>
        <Link href="/overview">Review shared budgets</Link>
      </section>
    </div>
    <p className="muted">Control snapshot at {report.controls_as_of}. {report.scope}</p>
  </>;
}

export default function SecurityCenter() {
  const [session, setSession] = useState(null);
  const [report, setReport] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  function disconnect() {
    setSession(null);
    setReport(null);
    setError("");
  }

  async function check(credentials) {
    setBusy(true);
    setError("");
    try {
      const result = await readSecurityReport(credentials);
      setReport(result);
      setSession(credentials);
    } catch (failure) {
      // Clear old results so an unavailable check cannot appear verified.
      disconnect();
      setError(failure instanceof TypeError ? "Security checks unavailable. Reconnect to retry." : failure.message);
    } finally {
      setBusy(false);
    }
  }

  return <>
    <OperatorHeader section="security" session={session} busy={busy} onDisconnect={disconnect} />
    <main id="main" tabIndex={-1} className="shell security">
      <div className="intro"><h1>Security center</h1>
        <p>Verify the stored audit chain and review organization controls. These checks are read only.</p>
      </div>
      {!report ? <ConnectionForm action="Check security" busy={busy} error={error} onConnect={check} /> : <>
        <div className="toolbar">
          <span role="status">{busy ? "Checking controls and records..." : "Checked " + new Date(report.checked_at).toLocaleString()}</span>
          <button disabled={busy} onClick={() => check(session)}>Check again</button>
          <button className="primary" disabled={busy} onClick={() => download(report)}>Download JSON</button>
        </div>
        {!busy && <Findings report={report} />}
      </>}
    </main>
  </>;
}
