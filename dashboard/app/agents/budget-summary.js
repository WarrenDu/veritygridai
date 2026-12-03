"use client";

import { useEffect, useState } from "react";
import { budgetUtilization, readBudget } from "./budget-api.mjs";

const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const timestamp = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium", timeStyle: "short", timeZone: "UTC",
});
const policyMessages = {
  NO_POLICY: "No active policy applies to this agent.",
  MULTIPLE_POLICIES: "Multiple active policies apply. The gateway requires exactly one.",
  INVALID_POLICY: "The active policy has invalid rules.",
};

function BudgetPeriod({ name, period, policyActive }) {
  const utilization = budgetUtilization(period);
  return <section className="budget-period" aria-label={`${name} budget`}>
    <h4>{name}</h4>
    <div className="budget-spent">
      <strong>{money.format(period.spent)}</strong>
      {period.limit !== null && <span> of {money.format(period.limit)}</span>}
    </div>
    {Number(period.reserved) > 0 && <p>{money.format(period.reserved)} reserved</p>}
    {utilization !== null && Number.isFinite(utilization) && <progress aria-label={`${name} budget used or reserved`}
      value={utilization} max={100} />}
    <p>{period.remaining !== null ? `${money.format(period.remaining)} remaining`
      : policyActive ? "No limit configured" : "Limit unavailable"}</p>
    <small>Resets {timestamp.format(new Date(period.resets_at))} UTC</small>
  </section>;
}

export default function BudgetSummary({ session, agentId, policyRevision }) {
  const [result, setResult] = useState(null);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let current = true;
    readBudget(session, agentId).then((budget) => {
      if (current) setResult({ budget, refresh, policyRevision });
    }).catch((failure) => {
      if (current) setResult({ error: failure.message, refresh, policyRevision });
    });
    return () => { current = false; };
  }, [session, agentId, refresh, policyRevision]);

  const loading = result === null || result.refresh !== refresh || result.policyRevision !== policyRevision;
  const budget = loading ? null : result.budget;
  const policyActive = budget?.policy_status === "ACTIVE";

  return <section className="budget-summary" aria-label="Refund budgets">
    <div className="detail-heading"><h3>Refund budgets</h3>
      <button disabled={loading} onClick={() => setRefresh((count) => count + 1)}>Refresh budget</button>
    </div>
    {loading ? <p className="muted" role="status">Loading refund budgets…</p> : result.error
      ? <p className="error" role="alert">{result.error}</p> : <>
        {policyActive ? <p className="muted">Policy {budget.policy_version}</p>
          : <p className="error">{policyMessages[budget.policy_status]}</p>}
        <div className="budget-periods">
          <BudgetPeriod name="Daily" period={budget.daily} policyActive={policyActive} />
          <BudgetPeriod name="Monthly" period={budget.monthly} policyActive={policyActive} />
        </div>
        <small className="muted">As of {timestamp.format(new Date(budget.as_of))} UTC</small>
      </>}
  </section>;
}
