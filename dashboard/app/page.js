"use client";

import { useState } from "react";

const pageSize = 20;
const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const date = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

async function approvals(session, path = "", query = {}, options = {}) {
  const params = new URLSearchParams({ organization_id: session.organization, ...query });
  const response = await fetch(`/api/approvals${path}?${params}`, {
    ...options, cache: "no-store",
    headers: { Authorization: `Bearer ${session.token}`, "Content-Type": "application/json" },
  });
  if (response.status === 401) throw new Error("The reviewer token was rejected for this organization.");
  if (response.status === 404) throw new Error("This request is unavailable. It may have expired or already been reviewed.");
  if (!response.ok) throw new Error(`The gateway could not complete the request (HTTP ${response.status}).`);
  return response.json();
}

function amount(value) {
  return value == null ? "—" : money.format(Number(value));
}

function Status({ value }) {
  return <span className={`badge ${value.toLowerCase()}`}>{value[0] + value.slice(1).toLowerCase()}</span>;
}

export default function ApprovalQueue() {
  const [session, setSession] = useState(null);
  const [pendingOnly, setPendingOnly] = useState(true);
  const [offset, setOffset] = useState(0);
  const [rows, setRows] = useState([]);
  const [selected, setSelected] = useState(null);
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function run(operation) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await operation();
    } catch (failure) {
      setError(failure instanceof TypeError ? "Could not connect to the gateway. Check that it is running." : failure.message);
    } finally {
      setBusy(false);
    }
  }

  async function load(connection, pending, start) {
    const page = await approvals(connection, "", { pending_only: pending, limit: pageSize + 1, offset: start });
    setPendingOnly(pending);
    setOffset(start);
    setRows(page);
  }

  function connect(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const connection = { organization: form.get("organization").trim(), token: form.get("token").trim() };
    run(async () => {
      if (!connection.organization || !connection.token) throw new Error("Enter an organization ID and reviewer token.");
      await load(connection, true, 0);
      setSession(connection);
    });
  }

  function browse(pending, start) {
    run(async () => {
      await load(session, pending, start);
      setSelected(null);
      setComment("");
    });
  }

  function select(id) {
    setSelected(null);
    setComment("");
    run(async () => setSelected(await approvals(session, `/${encodeURIComponent(id)}`)));
  }

  function review(action) {
    run(async () => {
      const path = `/${encodeURIComponent(selected.id)}`;
      let reviewed;
      try {
        reviewed = await approvals(session, `${path}/${action}`, {}, {
          method: "POST", body: JSON.stringify({ comment: comment.trim() || null }),
        });
      } catch (failure) {
        setSelected(null);
        throw failure;
      }
      setSelected({ ...selected, ...reviewed });
      setRows((current) => current.flatMap((row) => row.id !== reviewed.id ? [row] : pendingOnly ? [] : [reviewed]));
      setNotice(`Request ${reviewed.status.toLowerCase()}.`);
      await load(session, pendingOnly, offset);
    });
  }

  function disconnect() {
    setSession(null);
    setRows([]);
    setSelected(null);
    setComment("");
    setError("");
    setNotice("");
  }

  return (
    <>
      <header className="top"><div className="shell top-inner">
        <div className="brand"><span className="brand-mark" aria-hidden="true">V</span>VerityGrid</div>
        <div className="top-actions">{session ? <><span className="organization">{session.organization}</span>
          <button className="quiet" onClick={disconnect} disabled={busy}>Disconnect</button></> : <span>Operator console</span>}</div>
      </div></header>
      <main className="shell">
        <div className="intro"><h1>Approval queue</h1><p>Review refund requests that need a human decision.</p></div>
        {!session ? (
          <form className="panel connection" method="post" onSubmit={connect}>
            <h2>Connect to your organization</h2>
            <label>Organization ID<input name="organization" defaultValue="demo-org" required /></label>
            <label>Reviewer token<input name="token" type="password" autoComplete="off" required /></label>
            {error && <p className="error" role="alert">{error}</p>}
            <button className="primary" disabled={busy}>{busy ? "Connecting…" : "Load approval queue"}</button>
          </form>
        ) : (
          <>
            <div className="toolbar">
              <div className="filters" aria-label="Request filter" role="group">
                <button aria-pressed={pendingOnly} disabled={busy} onClick={() => browse(true, 0)}>Pending</button>
                <button aria-pressed={!pendingOnly} disabled={busy} onClick={() => browse(false, 0)}>All requests</button>
              </div>
              <button disabled={busy} onClick={() => browse(pendingOnly, offset)}>{busy ? "Working…" : "Refresh"}</button>
            </div>
            {error && <p className="error" role="alert">{error}</p>}
            {notice && <p className="notice" role="status">{notice}</p>}
            <div className="workspace">
              <section className="panel" aria-label="Requests">
                {rows.length ? <div className="table-scroll"><table>
                  <thead><tr><th scope="col">Order / agent</th><th scope="col">Refund</th><th scope="col">Status</th></tr></thead>
                  <tbody>{rows.slice(0, pageSize).map((row) => <tr key={row.id} data-selected={selected?.id === row.id}>
                    <td><button className="row-link" disabled={busy} onClick={() => select(row.id)}
                      aria-pressed={selected?.id === row.id} aria-label={`Review ${row.parameters.order_id ?? row.tool_name}, ${row.agent_id}, ${row.id}`}>
                      {row.parameters.order_id ?? row.tool_name}</button><small>{row.agent_id}</small></td>
                    <td className="amount">{amount(row.parameters.amount)}</td><td><Status value={row.status} /></td>
                  </tr>)}</tbody>
                </table></div> : <div className="empty"><h2>{pendingOnly ? "No pending requests" : "No requests found"}</h2>
                  <p>New requests will appear here after you refresh.</p></div>}
                {(offset > 0 || rows.length > pageSize) && <div className="pagination">
                  <button disabled={busy || offset === 0} onClick={() => browse(pendingOnly, offset - pageSize)}>Previous</button>
                  <span>Page {offset / pageSize + 1}</span>
                  <button disabled={busy || rows.length <= pageSize} onClick={() => browse(pendingOnly, offset + pageSize)}>Next</button>
                </div>}
              </section>
              <section className="panel detail" aria-label="Request details">
                {selected ? <>
                  <div className="detail-heading"><h2>Request details</h2><Status value={selected.status} /></div>
                  <div className="refund"><span>Refund amount</span><strong>{amount(selected.parameters.amount)}</strong></div>
                  <dl>
                    <dt>Order</dt><dd>{selected.parameters.order_id ?? "—"}</dd>
                    <dt>Agent</dt><dd>{selected.agent_id}</dd>
                    <dt>Tool</dt><dd>{selected.tool_name}</dd>
                    <dt>Policy version</dt><dd>{selected.policy_version}</dd>
                    <dt>Requested</dt><dd>{date.format(new Date(selected.created_at))}</dd>
                    <dt>Expires</dt><dd>{date.format(new Date(selected.expires_at))}</dd>
                  </dl>
                  <p className="reason">{selected.policy_rules?.approval_threshold != null
                    ? `This refund exceeded the policy’s ${amount(selected.policy_rules.approval_threshold)} approval threshold.`
                    : "The gateway required human approval for this request."}</p>
                  {selected.status === "PENDING" ? <>
                    <label>Review comment <span className="optional">(optional)</span>
                      <textarea rows={3} maxLength={1000} value={comment} disabled={busy} onChange={(event) => setComment(event.target.value)} />
                    </label>
                    <div className="review-actions">
                      <button className="danger" disabled={busy} onClick={() => review("reject")}>Reject</button>
                      <button className="primary" disabled={busy} onClick={() => review("approve")}>Approve</button>
                    </div>
                  </> : selected.comment && <p className="reason"><strong>Review comment</strong><br />{selected.comment}</p>}
                </> : <div className="detail-empty"><h2>Request details</h2><p>Select a request to inspect its policy and refund details.</p></div>}
              </section>
            </div>
          </>
        )}
      </main>
    </>
  );
}
