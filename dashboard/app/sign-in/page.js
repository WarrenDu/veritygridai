"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";

function csrf() {
  return document.cookie.split("; ").find(part => part.startsWith("__Host-vg-csrf="))?.split("=")[1];
}

export default function SignIn() {
  const [state, setState] = useState(null);
  const [message, setMessage] = useState("");
  const [org, setOrg] = useState("");
  const [role, setRole] = useState("REVIEWER");
  const [selection, setSelection] = useState(null);
  const subject = useRef(null);
  const reviewerId = useRef(null);
  const request = useRef(null);
  const channel = useRef(null);
  const signingOut = useRef(false);

  async function refresh(notice = "") {
    const proof = csrf();
    if (signingOut.current) return;
    const started = performance.now();
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setState(null);
    setSelection(null);
    setMessage(notice);
    try {
      const response = await fetch("/auth/session", {
        cache: "no-store", redirect: "error", signal: controller.signal,
      });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (typeof data.authenticated !== "boolean") throw new Error();
      if (data.authenticated) {
        if (!Number.isSafeInteger(data.expires_in_ms) || data.expires_in_ms <= 0) throw new Error();
        if (proof !== csrf()) throw new Error();
        data.proof = proof;
        data.deadline = started + data.expires_in_ms;
        if (data.deadline <= performance.now()) {
          // A slow response can arrive after our conservative deadline. Keep the
          // workspace hidden until the server can confirm expiry and clear cookies.
          window.setTimeout(() => {
            if (!controller.signal.aborted) refresh();
          }, Math.min(data.expires_in_ms, 1000));
          return;
        }
      }
      if (!controller.signal.aborted) setState(data);
    } catch {
      if (!controller.signal.aborted) setState({ unavailable: true });
    }
  }

  useEffect(() => {
    refresh();
    const restore = event => { if (event.persisted) refresh(); };
    window.addEventListener("pageshow", restore);
    if ("BroadcastChannel" in window) {
      channel.current = new BroadcastChannel("vg-browser-session");
      channel.current.onmessage = () => refresh();
    }

    return () => {
      request.current?.abort();
      window.removeEventListener("pageshow", restore);
      channel.current?.close();
      channel.current = null;
    };
  }, []);

  useEffect(() => {
    if (!state?.authenticated) return;
    const timeout = window.setTimeout(() => refresh(), Math.max(0, state.deadline - performance.now()));
    const recheck = () => { if (document.visibilityState === "visible") refresh(); };
    document.addEventListener("visibilitychange", recheck);
    return () => {
      window.clearTimeout(timeout);
      document.removeEventListener("visibilitychange", recheck);
    };
  }, [state]);

  async function submitDecision(event) {
    event.preventDefault();
    if (!state.proof || csrf() !== state.proof || performance.now() >= state.deadline) {
      await refresh("Session changed. Review the request again.");
      return;
    }
    const disabling = selection.decision === "disable";
    const payload = { organization: state.organization, ...selection };
    if (selection.decision === "approve") payload.subject = subject.current.value;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setSelection(null);
    setState(null);
    setMessage("");
    let notice = disabling ? "Disablement could not be confirmed. Check the audit record before retrying." :
      "Decision could not be confirmed. Check the queue before trying again.";
    try {
      const response = await fetch(disabling ? "/auth/reviewers/disable" : "/auth/reviewers/decision", {
        method: "POST", cache: "no-store", redirect: "error", signal: controller.signal,
        headers: { "Content-Type": "application/json", "X-CSRF-Token": state.proof },
        body: JSON.stringify(payload),
      });
      if (response.status === 204) {
        notice = disabling ? "Reviewer disabled. Sessions revoked in this organization." :
          selection.decision === "approve" ? "Reviewer access granted." : "Request rejected.";
        channel.current?.postMessage("queue-changed");
      } else if (response.status === 404) {
        notice = disabling ? "Active reviewer unavailable. Check the organization and user ID." :
          "Request unavailable or identity did not match. Verify the details before retrying.";
      }
    } catch {
      // A lost response may follow a committed decision. Never replay it.
    }
    if (!controller.signal.aborted) await refresh(notice);
  }

  async function logout() {
    signingOut.current = true;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setState(null);
    try {
      const response = await fetch("/auth/logout", {
        method: "POST", signal: controller.signal, headers: { "X-CSRF-Token": csrf() || "" }, redirect: "error", cache: "no-store",
      });
      if (response.status !== 204) throw new Error();
      if (controller.signal.aborted) return;
      setState({ authenticated: false });
      setMessage("Signed out.");
      channel.current?.postMessage("signed-out");
    } catch {
      if (controller.signal.aborted) return;
      setState({ unavailable: true });
      setMessage("Sign-out could not be confirmed. Check your session and retry.");
    } finally {
      signingOut.current = false;
    }
  }

  return <main className="login-shell">
    <title>Organization sign-in | VerityGrid</title>
    <div className="brand"><span className="brand-mark" aria-hidden="true">V</span>VerityGrid</div>
    <div className="intro"><h1>{state?.authenticated ? "Your workspace" : "Organization sign-in"}</h1></div>
    {message && <p role="status" className="notice">{message}</p>}
    {!state ? <p role="status">Checking session...</p> : state.unavailable ?
      <section className="panel connection">
        <h2>Organization sign-in unavailable</h2>
        <p>Check with your administrator or use your existing operator token.</p>
        <button onClick={() => refresh()}>Check session</button>
        <Link href="/overview">Admin token sign-in</Link><Link href="/">Reviewer token sign-in</Link>
      </section> : state.authenticated ?
      <section className="panel connection">
        <h2>{state.organization}</h2>
        <p>{state.role === "ADMIN" ? "Administrator preview" : "Reviewer - Read-only preview"}</p>
        <p>Pending approvals <strong>{state.pending}</strong></p>
        {state.role === "ADMIN" && <p>Active agents <strong>{state.agents}</strong></p>}
        {state.role === "ADMIN" && state.reviewer_requests && (
          <section className="reviewer-queue" aria-label="Pending reviewer requests">
            <h3>Pending reviewer requests</h3>
            {state.reviewer_requests.items.length === 0 ? <p>No pending requests.</p> :
              <ol>{state.reviewer_requests.items.map(item => (
                <li key={item.request_id}>
                  <code>{item.request_id}</code>
                  <p>Expires <time dateTime={item.expires_at}>{new Date(item.expires_at).toLocaleString()}</time></p>
                  {selection?.request_id === item.request_id ?
                    <form method="post" key={selection.decision} onSubmit={submitDecision} autoComplete="off">
                      {selection.decision === "approve" ? <>
                        <p>Grant reviewer access to {state.organization}. Verify the request ID and subject through a trusted, independent source.</p>
                        <label>Provider subject<input ref={subject} type="password" required maxLength={255}
                          autoComplete="off" spellCheck={false} /></label>
                      </> : <p>Reject this request for {state.organization}? This consumes the request without granting access.</p>}
                      <div className="decision-actions">
                        <button type="submit">{selection.decision === "approve" ? "Confirm approval" : "Confirm rejection"}</button>
                        <button type="button" onClick={() => setSelection(null)}>Cancel</button>
                      </div>
                    </form> :
                    <div className="decision-actions">
                      <button onClick={() => setSelection({ request_id: item.request_id, decision: "approve" })}>Approve</button>
                      <button onClick={() => setSelection({ request_id: item.request_id, decision: "reject" })}>Reject</button>
                    </div>}
                </li>
              ))}</ol>}
            {state.reviewer_requests.has_more && <p>Showing the five earliest deadlines.</p>}
          </section>
        )}
        {state.role === "ADMIN" && (
          <section className="reviewer-queue" aria-label="Disable reviewer">
            <h3>Disable reviewer</h3>
            {selection?.decision === "disable" ?
              <form key="confirm-disable" method="post" onSubmit={submitDecision}>
                <code>{selection.user_id}</code>
                <p>Disable this reviewer in <strong>{state.organization}</strong> and revoke all their sessions here?
                  Their access in other organizations stays unchanged. This dashboard cannot undo the change.</p>
                <div className="decision-actions">
                  <button type="submit">Confirm disablement</button>
                  <button type="button" onClick={() => setSelection(null)}>Cancel</button>
                </div>
              </form> :
              <form method="post" autoComplete="off" onSubmit={event => {
                event.preventDefault();
                setSelection({ decision: "disable", user_id: reviewerId.current.value });
              }}>
                <p>Verify the user ID against the reviewer approval audit record for {state.organization}.</p>
                <label>Reviewer user ID<input ref={reviewerId} required maxLength={36} spellCheck={false} autoComplete="off"
                  pattern="[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}" /></label>
                <button type="submit">Review disablement</button>
              </form>}
          </section>
        )}
        <button onClick={() => refresh()}>Refresh</button>
        <button className="primary" onClick={logout}>Sign out</button>
      </section> :
      <form className="panel connection" method="post"
        action={"/auth/login?" + new URLSearchParams({ organization: org, role })}>
        {state.expired && <p role="alert">Your session ended. Sign in again.</p>}
        <label>Organization ID<input value={org} required maxLength={36} pattern="[A-Za-z0-9][A-Za-z0-9_.\-]{0,35}"
          autoComplete="off" onChange={event => setOrg(event.target.value)} /></label>
        <label>Role<select value={role} onChange={event => setRole(event.target.value)}>
          <option value="REVIEWER">Reviewer</option><option value="ADMIN">Administrator</option>
        </select></label>
        <p className="muted">Continue with your organization's identity provider. Access requires an existing membership.</p>
        <button className="primary">Continue to sign in</button>
      </form>}
  </main>;
}
