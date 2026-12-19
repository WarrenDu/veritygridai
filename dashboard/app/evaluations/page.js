"use client";

import { useState } from "react";
import { ConnectionForm, OperatorHeader } from "../operator";
import { filterScenarios, runRefundEvaluation } from "./api.mjs";

function Outcome({ value }) {
  return <><span>{value.status.replaceAll("_", " ")}</span><small><code>{value.reason_code}</code></small></>;
}

export default function EvaluationsPage() {
  const [session, setSession] = useState(null);
  const [report, setReport] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [failedOnly, setFailedOnly] = useState(false);
  const [search, setSearch] = useState("");

  async function run(connection) {
    setBusy(true);
    setError("");
    setReport(null);
    setFailedOnly(false);
    setSearch("");
    try {
      const result = await runRefundEvaluation(connection);
      setReport(result);
      setSession(connection);
    } catch (failure) {
      setError(failure instanceof TypeError ? "Could not reach the gateway." : failure.message);
    } finally {
      setBusy(false);
    }
  }

  function disconnect() {
    setSession(null);
    setReport(null);
    setError("");
  }

  const scenarios = report ? filterScenarios(report.scenarios, { failedOnly, search }) : [];

  return <>
    <OperatorHeader section="evaluations" session={session} busy={busy} onDisconnect={disconnect} />
    <main id="main" tabIndex={-1} className="shell">
      <div className="intro"><h1>Refund evaluations</h1>
        <p>Run the synthetic suite to check whether the verifier returns the expected status and reason for each scenario.</p>
      </div>
      {!session ? <ConnectionForm action="Run evaluation" busy={busy} error={error} onConnect={run} /> : <>
        <div className="toolbar evaluation-toolbar">
          {report && <div className="evaluation-meta">
            <span>Dataset <code>{report.dataset}</code></span>
            <span>Contract <code>{report.contract_id}</code> v{report.contract_version}</span>
          </div>}
          <button className="primary" disabled={busy} onClick={() => run(session)}>{busy ? "Running…" : "Run again"}</button>
        </div>
        {error && <p className="error" role="alert">{error}</p>}
        {busy && <p className="muted" role="status">Running synthetic refund scenarios…</p>}
        {report && <>
          <div className="panel evaluation-summary" role="status" aria-label="Evaluation result">
            <span><strong>{report.total}</strong> scenarios</span>
            <span><strong>{report.passed}</strong> passed</span>
            <span><strong>{report.failed}</strong> failed</span>
          </div>
          <div className="toolbar evaluation-filters">
            <div className="filters" role="group" aria-label="Scenario result filter">
              <button aria-pressed={!failedOnly} onClick={() => setFailedOnly(false)}>All scenarios</button>
              <button aria-pressed={failedOnly} onClick={() => setFailedOnly(true)}>Failed only</button>
            </div>
            <label>Search scenarios<input type="search" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
          </div>
          <section className="panel" aria-label="Scenario results">
            {scenarios.length ? <div className="table-scroll"><table className="evaluation-table">
              <thead><tr><th scope="col">Scenario</th><th scope="col">Expected</th><th scope="col">Actual</th><th scope="col">Result</th></tr></thead>
              <tbody>{scenarios.map((row) => <tr key={row.scenario}>
                <th scope="row">{row.scenario}</th>
                <td><Outcome value={row.expected} /></td>
                <td><Outcome value={row.actual} /></td>
                <td><span className={`badge ${row.passed ? "approved" : "rejected"}`}>{row.passed ? "Passed" : "Failed"}</span></td>
              </tr>)}</tbody>
            </table></div> : <div className="empty"><h2>{failedOnly && !search.trim() ? "No failed scenarios" : "No matching scenarios"}</h2></div>}
          </section>
        </>}
      </>}
    </main>
  </>;
}
