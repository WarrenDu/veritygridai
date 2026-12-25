import { useRef, useState } from "react";
import { budgetChange, pageSize, readHolds, saveBudget } from "./budget.mjs";

function LimitField({ label, value, onChange }) {
  return <fieldset>
    <legend>{label} limit</legend>
    <label className="limit-toggle">
      <input type="checkbox" checked={value === null}
        onChange={event => onChange(event.target.checked ? null : "")} />
      No {label.toLowerCase()} limit
    </label>
    {value !== null && <label>{label} amount (USD)
      <input inputMode="decimal" value={value} required onChange={event => onChange(event.target.value)} />
    </label>}
  </fieldset>;
}

const display = value => value === null ? "No limit" : "$" + value;
const canonical = value => value === null ? null : value.replace(/\.?0+$/, match =>
  value.includes(".") ? "" : match);

export function BudgetEditor({ session, budget, disabled, onSaved }) {
  const dialog = useRef(null);
  const [daily, setDaily] = useState(null);
  const [monthly, setMonthly] = useState(null);
  const [reason, setReason] = useState("");
  const [review, setReview] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  function open() {
    setDaily(budget.daily.limit);
    setMonthly(budget.monthly.limit);
    setReview(null);
    setReason("");
    setError("");
    dialog.current.showModal();
  }

  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    setError("");
    if (!review) {
      try {
        const change = budgetChange(daily, monthly, reason, budget.version);
        if (canonical(change.daily_limit) === canonical(budget.daily.limit)
            && canonical(change.monthly_limit) === canonical(budget.monthly.limit)) {
          throw new Error("Change at least one limit before saving.");
        }
        setReview(change);
      } catch (err) { setError(err.message); }
      return;
    }
    setBusy(true);
    try {
      const updated = await saveBudget(session, review);
      dialog.current.close();
      onSaved(updated);
    } catch (err) {
      setError(err instanceof TypeError ? "Save could not be confirmed. Cancel and refresh before retrying." : err.message);
    } finally { setBusy(false); }
  }

  return <>
    <button className="edit-limits" disabled={disabled} onClick={open}>Edit shared limits</button>
    <dialog ref={dialog} className="limit-editor" aria-labelledby="edit-title"
      onCancel={event => { if (busy) event.preventDefault(); }}>
      <form onSubmit={submit}>
        <h2 id="edit-title">{review ? "Review budget changes" : "Edit shared limits"}</h2>
        <p>All agents in <strong>{session.organization}</strong> · UTC calendar periods</p>
        {review ? <>
          <p>Daily: {display(budget.daily.limit)} → {display(review.daily_limit)}</p>
          <p>Monthly: {display(budget.monthly.limit)} → {display(review.monthly_limit)}</p>
          <p>Reason: {review.reason}</p>
          <p className="budget-warning">Saving invalidates existing approvals. Completed refunds and open holds still count toward the new limits.</p>
        </> : <>
          <LimitField label="Daily" value={daily} onChange={setDaily} />
          <LimitField label="Monthly" value={monthly} onChange={setMonthly} />
          <label>Reason for change<textarea value={reason} maxLength={1000} required
            onChange={event => setReason(event.target.value)} /></label>
        </>}
        {error && <p role="alert">{error}</p>}
        <div className="review-actions">
          <button type="button" disabled={busy} onClick={() => dialog.current.close()}>Cancel</button>
          {review && <button type="button" disabled={busy} onClick={() => { setReview(null); setError(""); }}>Back</button>}
          <button className="primary" disabled={busy}>{busy ? "Saving…" : review ? "Save limits" : "Review changes"}</button>
        </div>
      </form>
    </dialog>
  </>;
}

export function RefundHolds({ session, agentId }) {
  const [page, setPage] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function load(offset) {
    setBusy(true);
    setError("");
    try {
      const rows = await readHolds(session, offset, agentId);
      setPage({ rows, offset, at: new Date() });
    } catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }
  return <section className={agentId ? "holds agent-holds" : "panel holds"} aria-label="Refund holds">
    <div className="toolbar">
      <div>{agentId ? <h3>Open refund holds</h3> : <h2>Refunds awaiting reconciliation</h2>}
        <p>{agentId ? "This agent · All dates" : "Reserved funds"} · Oldest first · Read only</p></div>
      <button disabled={busy} onClick={() => load(0)}>{busy ? "Loading…" : page ? "Refresh holds" : "View holds"}</button>
    </div>
    {error && <p role="alert">{error} {page && "Showing the last successful update."}</p>}
    {page && <>
      {page.rows.length ? <div className="table-scroll"><table aria-label="Open refund holds">
        <thead><tr><th>Order</th>{!agentId && <th>Agent</th>}<th>Reserved</th><th>Opened (UTC)</th><th>Operation ID</th></tr></thead>
        <tbody>{page.rows.slice(0, pageSize).map(row => <tr key={row.operation_id}>
          <td>{row.order_id}</td>{!agentId && <td>{row.agent_id}</td>}<td>${row.amount}</td>
          <td>{new Date(row.reserved_at).toISOString().slice(0, 19).replace("T", " ")}</td>
          <td><code>{row.operation_id}</code></td>
        </tr>)}</tbody>
      </table></div> : <p>{page.offset ? "No more holds. Refresh to restart the list." : "No open refund holds."}</p>}
      <div className="pagination">
        <small>Checked {page.at.toLocaleTimeString()}</small>
        <button disabled={busy || !page.offset} onClick={() => load(page.offset - pageSize)}>Previous</button>
        <button disabled={busy || page.rows.length <= pageSize} onClick={() => load(page.offset + pageSize)}>Next</button>
      </div>
    </>}
  </section>;
}
