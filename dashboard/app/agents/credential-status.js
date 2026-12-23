import { useEffect, useState } from "react";
import { gatewayRequest } from "../gateway.mjs";

const labels = { ACTIVE: "Active", EXPIRED: "Expired", DISABLED: "Agent disabled", LEGACY: "Legacy" };
const timestamp = new Intl.DateTimeFormat("en-US", {
  dateStyle: "medium", timeStyle: "medium", timeZone: "UTC",
});

export default function CredentialStatus({ session, agent }) {
  const [revision, setRevision] = useState(0);
  const [result, setResult] = useState(null);

  useEffect(() => {
    let current = true;
    gatewayRequest(session, `agents/${encodeURIComponent(agent.id)}/credential-status`)
      .then(data => {
        if (!Object.hasOwn(labels, data.status) || !Number.isFinite(Date.parse(data.checked_at)) ||
            (data.scopes === null ? data.expires_at !== null :
              !Array.isArray(data.scopes) || !Number.isFinite(Date.parse(data.expires_at)))) {
          throw new Error("Invalid credential status");
        }
        if (current) setResult({ agent, revision, data });
      })
      .catch(() => {
        if (current) setResult({ agent, revision, error: true });
      });
    return () => { current = false; };
  }, [session, agent, revision]);

  const loading = result?.agent !== agent || result.revision !== revision;
  const data = loading ? null : result.data;
  return <section className="budget-summary" aria-label="Credential status">
    <div className="detail-heading">
      <h3>Credential status</h3>
      <button disabled={loading} onClick={() => setRevision(value => value + 1)}>Refresh status</button>
    </div>
    {loading ? <p>Checking credential…</p> : result.error ?
      <p role="alert">Could not load credential status. Refresh to try again.</p> : <>
        <p><strong>{labels[data.status]}</strong> as of {timestamp.format(new Date(data.checked_at))} UTC</p>
        {data.scopes === null ?
          <p>No scope or expiration record.{data.status === "LEGACY" && " Rotate the credential to set both."}</p> : <>
            <p>Granted scopes: {data.scopes.join(", ")}{data.scopes.includes("verify") && " (verify includes simulation)"}</p>
            <p>Expiration: {timestamp.format(new Date(data.expires_at))} UTC</p>
          </>}
      </>}
  </section>;
}
