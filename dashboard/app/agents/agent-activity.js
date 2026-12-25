import { useEffect, useState } from "react";
import { readActivity } from "./activity.mjs";

const timestamp = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium", timeStyle: "medium", timeZone: "UTC",
});

function ActivityPage({ session, agent }) {
  const [request, setRequest] = useState({ agent, page: 0, kind: "", tool: "" });
  const [result, setResult] = useState(null);
  const page = request.agent === agent ? request.page : 0;

  useEffect(() => {
    let current = true;
    readActivity(session, agent.id, page, request).then(data => {
      if (current) setResult({ agent, request, data });
    }).catch(() => {
      if (current) setResult({ agent, request, error: true });
    });
    return () => { current = false; };
  }, [session, agent, request, page]);

  const loading = result?.agent !== agent || result.request !== request;
  const go = (next, filters = {}) => setRequest({ ...request, agent, page: next, ...filters });
  return <>
    <div className="activity-filters">
      <label>Activity type
        <select value={request.kind} onChange={event => {
          const kind = event.target.value;
          go(0, { kind, tool: kind === "credential" ? "" : request.tool });
        }}>
          <option value="">All activity</option>
          <option value="verification">Policy decisions</option>
          <option value="approval">Approvals</option>
          <option value="execution">Executions</option>
          <option value="credential">Credential changes</option>
        </select>
      </label>
      <label>Activity tool
        <select value={request.tool} disabled={request.kind === "credential"}
          onChange={event => go(0, { tool: event.target.value })}>
          <option value="">All tools</option>
          <option value="get_order_status">Order lookup</option>
          <option value="issue_refund">Refund</option>
        </select>
      </label>
    </div>
    <div className="detail-heading">
      <p className="muted">Newest first. Approvals show their current status.</p>
      <button disabled={loading} onClick={() => go(0)}>Refresh activity</button>
    </div>
    {loading ? <p role="status">Loading activity…</p> : result.error ?
      <p role="alert">Could not load activity. Refresh to try again.</p> : <>
        {result.data.items.length ? <ol>
          {result.data.items.map(item => <li key={item.kind + item.id}>
            <div className="detail-heading">
              <strong>{item.kind}</strong><span className="badge">{item.outcome}</span>
            </div>
            {item.tool && <code>{item.tool}</code>}
            <time dateTime={item.timestamp}>{timestamp.format(new Date(item.timestamp))} UTC</time>
            <small>Record ID {item.id}</small>
          </li>)}
        </ol> : <p>{request.kind || request.tool ? "No matching activity." : "No activity on this page."}</p>}
        {(page > 0 || result.data.more) && <div className="pagination">
          <button disabled={!page} onClick={() => go(page - 1)}>Newer</button>
          <span>Page {page + 1}</span>
          <button disabled={!result.data.more} onClick={() => go(page + 1)}>Older</button>
        </div>}
      </>}
  </>;
}

export default function AgentActivity({ session, agent }) {
  const [open, setOpen] = useState(false);
  return <details className="agent-activity" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Agent activity</summary>
    {open && <ActivityPage session={session} agent={agent} />}
  </details>;
}
