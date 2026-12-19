"use client";

import Link from "next/link";
import { useReducer, useState } from "react";
import { ConnectionForm, OperatorHeader } from "../operator";
import { BudgetEditor, RefundHolds } from "./refunds";
import { initial, readOverview, summarize, transition } from "./model.mjs";

const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const dayLabel = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const outcomes = [["allowed", "Allowed"], ["review", "Approval required"], ["blocked", "Blocked"]];

function Activity({ activity, summary }) {
  const [selected, setSelected] = useState(null);
  const current = activity.find(day => day.date === selected) ?? activity.at(-1);
  function moveDay(event, index) {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const last = activity.length - 1;
    let next;
    switch (event.key) {
      case "Home": next = 0; break;
      case "End": next = last; break;
      case "ArrowLeft": next = Math.max(0, index - 1); break;
      case "ArrowRight": next = Math.min(last, index + 1); break;
      default: return;
    }
    event.preventDefault();
    setSelected(activity[next].date);
    event.currentTarget.parentElement.children[next].focus();
  }
  return <section className="panel trend">
    <h2>Verification activity</h2>
    <p>Each policy check counts once. A decision may not lead to a refund.</p>
    <div className="legend">{outcomes.map(([key, label]) =>
      <span key={key}><i className={key} />{label} <b>{summary[key]}</b></span>)}</div>
    {summary.total ? <>
      <div className="day-scroll"><div className="days" role="toolbar"
        aria-label="Daily counts. Use left and right arrows to select a day." style={{ minWidth: activity.length * 28 }}>
        {activity.map((day, index) => {
          const label = dayLabel.format(new Date(day.date));
          return <button key={day.date} aria-pressed={day.date === current.date}
            tabIndex={day.date === current.date ? 0 : -1} onKeyDown={event => moveDay(event, index)}
            aria-label={label + ": " + outcomes.map(([key, name]) => name + " " + day[key]).join(", ")}
            onClick={() => setSelected(day.date)}>
            <span className="column">{outcomes.map(([key]) => <span key={key} className={key}
              style={{ height: (100 * day[key] / summary.peak) + "%" }} />)}</span>
            <small>{activity.length === 7 || index % 5 === 0 ? day.date.slice(-2) : ""}</small>
          </button>;
        })}
      </div></div>
      <div className="selected-day" aria-live="polite"><strong>{dayLabel.format(new Date(current.date))} UTC</strong>
        {outcomes.map(([key, label]) => <span key={key}>{label} {current[key]}</span>)}</div>
    </> : <div className="blank-chart">No verification decisions in this period.</div>}
  </section>;
}

function Budgets({ budget, children }) {
  return <section className="panel budgets"><h2>Shared refund budget</h2>
    <p>All agents · UTC periods</p>
    {["daily", "monthly"].map(period => {
      const { spent, reserved, limit, remaining } = budget[period];
      const used = Number(spent) + Number(reserved);
      return <div className="usage" key={period}>
        <strong>{period === "daily" ? "Today" : "This month"}</strong>
        <div><b>{money.format(spent)}</b> spent</div>
        {limit !== null && <progress aria-label={period + " spent and reserved"}
          aria-valuetext={money.format(used) + " of " + money.format(limit)}
          value={Math.min(used, Number(limit))} max={Number(limit)} />}
        <p>{money.format(reserved)} reserved</p>
        <p>{limit === null ? "No shared limit" : money.format(remaining) + " left of " + money.format(limit)}</p>
      </div>;
    })}
    {children}
  </section>;
}

export default function Overview() {
  const [{ busy, error, data, days }, dispatch] = useReducer(transition, initial);
  const [session, setSession] = useState(null);
  const [notice, setNotice] = useState("");
  async function load(credentials, range) {
    setNotice("");
    dispatch({ type: "load" });
    try {
      const snapshot = await readOverview(credentials, range);
      setSession(credentials);
      dispatch({ type: "success", days: range, data: snapshot });
    } catch (err) {
      dispatch({ type: "failure", error: err.message });
    }
  }
  function connect(connection) {
    load(connection, 7);
  }
  const summary = data && summarize(data.activity);
  return <>
    <OperatorHeader section="overview" session={session} busy={busy}
      onDisconnect={() => { setSession(null); setNotice(""); dispatch({ type: "disconnect" }); }} />
    <main id="main" tabIndex={-1} className="shell overview">
      <div className="intro"><h1>Organization overview</h1>
        <p>{data ? "Updated " + new Date(data.budget.as_of).toLocaleString() : "Check policy decisions, pending approvals and refund spending."}</p>
      </div>
      {!data ? <ConnectionForm action="View overview" busy={busy} error={error} onConnect={connect} /> : <>
        <div className="toolbar">
          <span className={data.execution_paused ? "paused-state" : "active-state"}>{data.execution_paused ? "Execution paused" : "Execution enabled"}</span>
          <div className="filters">{[7, 30].map(n => <button key={n} disabled={busy}
            aria-pressed={days === n} onClick={() => load(session, n)}>{n} days</button>)}</div>
          <button disabled={busy} onClick={() => load(session, days)}>{busy ? "Updating…" : "Refresh"}</button>
        </div>
        {error && <p role="alert">{error} Showing the last successful update.</p>}
        <div className="metrics">
          <div className="panel">Verifications<strong>{summary.total}</strong>Last {days} UTC days</div>
          <div className="panel">Blocked<strong>{summary.blocked}</strong>Last {days} UTC days</div>
          <div className="panel">Pending approvals<strong>{data.pending_approvals}</strong><Link href="/">Review queue →</Link></div>
          <div className="panel">Active agents<strong>{data.active_agents}</strong><Link href="/agents">Manage agents →</Link></div>
        </div>
        {notice && <p className="notice" role="status">{notice}</p>}
        <div className="insights"><Activity activity={data.activity} summary={summary} />
          <Budgets budget={data.budget}>
            <BudgetEditor session={session} budget={data.budget} disabled={busy || Boolean(error)}
              onSaved={budget => {
                dispatch({ type: "success", days, data: { ...data, budget } });
                load(session, days);
                setNotice("Shared limits saved. Existing approvals must be requested again.");
              }} />
          </Budgets>
        </div>
        <RefundHolds session={session} />
      </>}
    </main>
  </>;
}
