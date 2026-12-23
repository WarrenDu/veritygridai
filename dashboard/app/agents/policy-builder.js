import { builderRules, combinedPermission, permission, setAgentPermission, setPermission, setRestriction } from "./policy-rules.mjs";
import OrderScope from "./order-scope";

const tools = [
  { name: "get_order_status", label: "Order lookup", effect: "read_only", category: "Read-only actions" },
  { name: "issue_refund", label: "Refund", effect: "financial", category: "Financial actions" },
];

export default function PolicyBuilder({ text, agentId, disabled, onChange }) {
  const rules = builderRules(text);
  if (!rules) return <p className="muted">Check the tool lists, order rules, restrictions and limits in the JSON editor to use the builder.</p>;

  function update(next) {
    onChange(JSON.stringify(next, null, 2));
  }

  return <>
    <fieldset className="policy-builder" disabled={disabled}>
      <legend>Tool permissions</legend>
      {tools.map(({ name, label, effect, category }) => <div key={name}>
        <div className="form-columns">
          <label>{label} access
            <select value={permission(rules, name)}
              onChange={event => update(setPermission(rules, name, event.target.value))}>
              <option value="unset">No grant</option>
              <option value="allow">Allow</option>
              <option value="deny">Explicit deny</option>
            </select>
          </label>
          <label>{category}
            <select value={rules.effect_rules?.[effect] ?? ""}
              onChange={event => update(setRestriction(rules, effect, event.target.value))}>
              <option value="">Standard checks</option>
              <option value="REQUIRE_APPROVAL">Require review</option>
              <option value="BLOCK">Block</option>
            </select>
          </label>
        </div>
      </div>)}
      <p className="muted">Restrictions apply to every action in the category. Allow still requires registration and all policy checks.</p>
    </fieldset>
    <fieldset className="policy-builder" disabled={disabled}>
      <legend>Agent-specific permissions</legend>
      <p className="muted">Rules for <strong>{agentId}</strong> combine with the general permissions above. An explicit deny in either list wins.</p>
      <div className="form-columns">
        {tools.map(({ name, label }) => <div key={name}>
          <label>{label} rule for this agent
            <select value={permission(rules, name, agentId)}
              onChange={event => update(setAgentPermission(rules, agentId, name, event.target.value))}>
              <option value="unset">Use general rules</option>
              <option value="allow">Allow</option>
              <option value="deny">Explicit deny</option>
            </select>
          </label>
          <p className="muted" aria-live="polite">Combined permission: {
            { deny: "Explicit deny", allow: "Granted, subject to policy checks", unset: "No grant" }[combinedPermission(rules, name, agentId)]
          }</p>
        </div>)}
      </div>
    </fieldset>
    <fieldset className="policy-builder" disabled={disabled}>
      <legend>Order access</legend>
      <p className="muted">Each action can narrow the shared list. Denials always win. Use exact IDs such as ORDER-1024.</p>
      <OrderScope rules={rules} label="Shared" update={update} />
      {tools.map(({ name, label }) =>
        <OrderScope key={name} rules={rules} label={label} tool={name} update={update} />)}
    </fieldset>
    <fieldset className="policy-builder" disabled={disabled}>
      <legend>Refund limits (USD)</legend>
      <div className="form-columns">
        {[
          ["daily_limit", "Daily limit"],
          ["monthly_limit", "Monthly limit"],
          ["approval_threshold", "Review above"],
        ].map(([field, label]) => <label key={field}>{label}
          <input inputMode="decimal" value={rules[field] ?? ""} required={field !== "monthly_limit"}
            placeholder={field === "monthly_limit" ? "No limit" : "Required"}
            onChange={event => update({ ...rules, [field]: field === "monthly_limit" && !event.target.value
              ? null : event.target.value })} />
        </label>)}
      </div>
      <p className="muted">Leave the monthly limit blank to remove it. Refunds above the review threshold need human approval.</p>
    </fieldset>
  </>;
}
