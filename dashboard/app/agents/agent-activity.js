import { useEffect, useState } from "react";
import { readActivity } from "./activity.mjs";

const timestamp = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium", timeStyle: "medium", timeZone: "UTC",
});

function ActivityPage({ session, agent }) {
  const [request, setRequest] = useState({ agent, page: 0 });
  const [result, setResult] = useState(null);
  const page = request.agent === agent ? request.page : 0;

  useEffect(() => {
    let current = true;
    readActivity(session, agent.id, page).then(data => {
      if (current) setResult({ agent, request, data });
    }).catch(() => {
      if (current) setResult({ agent, request, error: true });
    });
    return () => { current = false; };
  }, [session, agent, request, page]);

  const loading = result?.agent !== agent || result.request !== request;
  const go = next => setRequest({ agent, page: next });
  return <>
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
        </ol> : <p>No activity on this page.</p>}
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
