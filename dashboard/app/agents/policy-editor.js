"use client";

import { useEffect, useState } from "react";
import { gatewayRequest } from "../gateway.mjs";
import { previewActions, previewSummary } from "./preview.mjs";
import PolicyBuilder from "./policy-builder";

const pageSize = 20;
const starterRules = JSON.stringify({
  allow_tools: [], deny_tools: [], daily_limit: "500.00", approval_threshold: "100.00",
}, null, 2);

export default function PolicyEditor({ session, agent, agentBusy, onPublished }) {
  const [policies, setPolicies] = useState([]);
  const [rules, setRules] = useState(starterRules);
  const [version, setVersion] = useState("");
  const [preview, setPreview] = useState(null);
  const [mode, setMode] = useState("issue_refund");
  const [hasMore, setHasMore] = useState(false);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const path = `agents/${encodeURIComponent(agent.id)}/policies`;

  useEffect(() => {
    let current = true;
    gatewayRequest(session, path, { query: { limit: pageSize + 1 } }).then((page) => {
      if (!current) return;
      setPolicies(page.slice(0, pageSize));
      setHasMore(page.length > pageSize);
      const active = page.find((policy) => policy.active);
      if (active) setRules(JSON.stringify(active.rules, null, 2));
    }).catch((failure) => {
      if (current) setError(failure.message);
    }).finally(() => {
      if (current) setBusy(false);
    });
    return () => { current = false; };
  }, [session, path]);

  async function run(operation) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await operation();
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  function submit(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const action = event.nativeEvent.submitter?.value;
    if (action !== "preview" && action !== "publish") return;
    setPreview(null);
    if (action === "publish" && !window.confirm(`Publish policy ${version}? It will become this agent’s active policy.`)) return;
    run(async () => {
      let parsed;
      try {
        parsed = JSON.parse(rules);
      } catch {
        throw new Error("Enter valid JSON for the policy rules.");
      }
      if (action === "preview") {
        const actions = previewActions(mode, form.get("order"), form.get("amount"));
        const results = await Promise.all(actions.map(async (request) => {
          const result = await gatewayRequest(session, `${path}/preview`, {
            method: "POST", body: { rules: parsed, ...request },
          });
          return previewSummary(request.tool, result);
        }));
        setPreview(results);
      } else {
        const published = await gatewayRequest(session, path, { method: "POST", body: { version, rules: parsed } });
        setPolicies([published, ...policies.map((policy) => ({ ...policy, active: false }))]);
        setRules(JSON.stringify(published.rules, null, 2));
        setVersion("");
        setNotice(`Policy ${published.version} published.`);
        onPublished();
        const page = await gatewayRequest(session, path, { query: { limit: pageSize + 1 } });
        setPolicies(page.slice(0, pageSize));
        setHasMore(page.length > pageSize);
      }
    });
  }

  function loadMorePolicies() {
    run(async () => {
      const page = await gatewayRequest(session, path, { query: { offset: policies.length, limit: pageSize + 1 } });
      const loaded = new Set(policies.map((policy) => policy.version));
      setPolicies([...policies, ...page.slice(0, pageSize).filter((policy) => !loaded.has(policy.version))]);
      setHasMore(page.length > pageSize);
    });
  }

  return <div className="policy-editor">
    <h3>Policy versions</h3>
    {error && <p className="error" role="alert">{error}</p>}
    {notice && <p className="notice" role="status">{notice}</p>}
    {policies.length ? <ul className="policy-versions">{policies.map((policy) => <li key={policy.version}>
      <button className="row-link" disabled={busy || agentBusy} onClick={() => {
        setRules(JSON.stringify(policy.rules, null, 2));
        setVersion("");
        setPreview(null);
        setNotice(`Loaded rules from ${policy.version} into the editor.`);
      }}>{policy.version}</button>
      <span className={`badge ${policy.active ? "approved" : ""}`}>{policy.active ? "Active" : "Inactive"}</span>
    </li>)}</ul> : !busy && <p className="muted">No agent-specific policy versions.</p>}
    {hasMore && <button disabled={busy || agentBusy} onClick={loadMorePolicies}>Load more versions</button>}
    <form className="stack" method="post" onSubmit={submit} onChange={() => setPreview(null)}>
      <PolicyBuilder text={rules} agentId={agent.id} disabled={busy || agentBusy} onChange={next => {
        setRules(next);
        setPreview(null);
      }} />
      <details className="policy-json">
        <summary>Advanced JSON editor</summary>
        <label>Policy rules (JSON)<textarea className="policy-code" rows={10} value={rules}
          disabled={busy || agentBusy} onChange={(event) => setRules(event.target.value)} /></label>
      </details>
      <fieldset className="policy-preview" disabled={busy || agentBusy}>
        <legend>Preview draft policy</legend>
        <label>Action
          <select value={mode} onChange={(event) => setMode(event.target.value)}>
            <option value="issue_refund">Refund</option>
            <option value="get_order_status">Order lookup</option>
            <option value="both">Compare both</option>
          </select>
        </label>
        <div className="form-columns">
          <label>Order ID<input name="order" defaultValue="ORDER-1024" /></label>
          <label hidden={mode === "get_order_status"}>Refund amount<input name="amount" defaultValue="150.00"
            disabled={mode === "get_order_status"} inputMode="decimal" /></label>
        </div>
        <button value="preview" formNoValidate>Preview policy</button>
        <p className="muted">Checks draft rules without retrieving order data, moving funds or requesting approval.</p>
        {preview && <div role="status" className="preview-results">
          {preview.map((result) => <div key={result.action}>
            <div className="detail-heading"><strong>{result.action}</strong>
              <span className={`badge ${result.style}`}>{result.label}</span>
            </div>
            <p>{result.explanation}</p>
            <code>{result.reasons}</code>
          </div>)}
        </div>}
      </fieldset>
      <label>New version name<input value={version} required maxLength={50} pattern="[a-zA-Z0-9][a-zA-Z0-9._\-]{0,49}"
        disabled={busy || agentBusy || !agent.active} onChange={(event) => setVersion(event.target.value)} /></label>
      <button className="primary" value="publish" disabled={busy || agentBusy || !agent.active}>Publish policy</button>
    </form>
  </div>;
}
