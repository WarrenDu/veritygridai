import { scenarioLimit } from "./preview.mjs";

export default function ScenarioPreview({ scenarios, preview, disabled, onChange, onDuplicate }) {
  function edit(id, change) {
    onChange(scenarios.map(item => item.id === id ? { ...item, ...change } : item));
  }

  return <fieldset className="policy-preview" disabled={disabled}>
    <legend>Preview draft policy</legend>
    <p className="muted">Test up to {scenarioLimit} scenarios. Each checks the draft independently without retrieving order data, moving funds or requesting approval.</p>
    {scenarios.map((item, index) => <div key={item.id} className="scenario" role="group" aria-label={`Scenario ${index + 1}`}>
      <div className="detail-heading">
        <strong>Scenario {index + 1}</strong>
        <div>
          <button type="button" className="row-link" disabled={scenarios.length >= scenarioLimit}
            onClick={() => onDuplicate(item)}>Duplicate</button>
          {scenarios.length > 1 && <button type="button" className="row-link"
            onClick={() => onChange(scenarios.filter(row => row.id !== item.id))}>Remove</button>}
        </div>
      </div>
      <label>Action
        <select value={item.mode} onChange={event => edit(item.id, { mode: event.target.value })}>
          <option value="issue_refund">Refund</option>
          <option value="get_order_status">Order lookup</option>
          <option value="both">Compare both</option>
        </select>
      </label>
      <div className="form-columns">
        <label>Order ID<input value={item.orderId} onChange={event => edit(item.id, { orderId: event.target.value })} /></label>
        {item.mode !== "get_order_status" && <label>Refund amount<input value={item.amount} inputMode="decimal"
          onChange={event => edit(item.id, { amount: event.target.value })} /></label>}
      </div>
    </div>)}
    <button value="preview" formNoValidate>Preview policy</button>
    {preview && <div role="status" className="preview-results">
      <p>{preview.totals.ALLOW} allowed · {preview.totals.BLOCK} blocked · {preview.totals.REQUIRE_APPROVAL} for review</p>
      {preview.results.map(result => <div key={`${result.scenario}-${result.action}`}>
        <small>Scenario {result.scenario} · {result.orderId}</small>
        <div className="detail-heading">
          <strong>{result.action}{result.amount != null && ` $${result.amount}`}</strong>
          <span className={`badge ${result.style}`}>{result.label}</span>
        </div>
        <p>{result.explanation}</p>
        <code>{result.reasons}</code>
      </div>)}
    </div>}
  </fieldset>;
}
