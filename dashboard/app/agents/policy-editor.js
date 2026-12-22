"use client";

import { useEffect, useRef, useState } from "react";
import { gatewayRequest } from "../gateway.mjs";
import { previewScenarios } from "./preview.mjs";
import ScenarioPreview from "./scenario-preview";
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
  const [scenarios, setScenarios] = useState([{ id: 1, mode: "issue_refund", orderId: "ORDER-1024", amount: "150.00" }]);
  const nextId = useRef(2);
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
        setPreview(await previewScenarios(scenarios, request =>
          gatewayRequest(session, `${path}/preview`, { method: "POST", body: { rules: parsed, ...request } })));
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
      <ScenarioPreview scenarios={scenarios} preview={preview} disabled={busy || agentBusy}
        onChange={next => { setScenarios(next); setPreview(null); }}
        onDuplicate={item => {
          setScenarios([...scenarios, { ...item, id: nextId.current++ }]);
          setPreview(null);
        }} />
      <label>New version name<input value={version} required maxLength={50} pattern="[a-zA-Z0-9][a-zA-Z0-9._\-]{0,49}"
        disabled={busy || agentBusy || !agent.active} onChange={(event) => setVersion(event.target.value)} /></label>
      <button className="primary" value="publish" disabled={busy || agentBusy || !agent.active}>Publish policy</button>
    </form>
  </div>;
}
