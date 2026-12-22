import { setOrderList } from "./policy-rules.mjs";

function OrderList({ title, orders, onChange }) {
  return <div className="order-list">
    {orders.length > 0 && <strong>{title === "allowed" ? "Allowed orders" : "Denied orders"}</strong>}
    {orders.map((id, index) => <div key={index}>
      <input aria-label={`${title} order ${index + 1}`} value={id} placeholder="ORDER-1024"
        required pattern="ORDER-[0-9]{1,12}" title="Enter ORDER- followed by 1 to 12 digits"
        onChange={event => onChange(orders.map((current, i) => i === index ? event.target.value : current))} />
      <button type="button" aria-label={`Remove ${title} order ${index + 1}`}
        onClick={() => onChange(orders.filter((_, i) => i !== index))}>Remove</button>
    </div>)}
    <button type="button" className="row-link"
      onClick={() => onChange([...orders, ""])}>+ Add {title} order</button>
  </div>;
}

export default function OrderScope({ rules, tool, label, update }) {
  const scope = tool ? rules.tool_order_scopes?.[tool] : rules;
  const allowed = scope?.allow_orders;
  const denied = scope?.deny_orders ?? [];
  const limited = allowed != null;
  const change = (field, orders) => update(setOrderList(rules, tool, field, orders));
  const summary = limited ? (allowed.length ? `${allowed.length} listed` : "No orders")
    : tool ? "Shared rules" : "All orders";

  return <details className="order-scope">
    <summary>{label} <span>{summary}{denied.length > 0 && ` · ${denied.length} denied`}</span></summary>
    <label>{label} allow list
      <select value={limited ? "listed" : "all"} onChange={event =>
        change("allow_orders", event.target.value === "listed" ? [] : null)}>
        <option value="all">{tool ? "Use shared rules" : "All orders"}</option>
        <option value="listed">Only listed orders</option>
      </select>
    </label>
    {limited && <>
      {!allowed.length && <p className="muted">This empty list blocks every order.</p>}
      <OrderList title="allowed" orders={allowed} onChange={orders => change("allow_orders", orders)} />
    </>}
    <OrderList title="denied" orders={denied} onChange={orders => change("deny_orders", orders)} />
  </details>;
}
