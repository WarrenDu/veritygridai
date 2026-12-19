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
  const request = useRef(null);

  async function refresh() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setState(null);
    setMessage("");
    try {
      const response = await fetch("/auth/session", {
        cache: "no-store", redirect: "error", signal: controller.signal,
      });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (typeof data.authenticated !== "boolean") throw new Error();
      if (!controller.signal.aborted) setState(data);
    } catch {
      if (!controller.signal.aborted) setState({ unavailable: true });
    }
  }

  useEffect(() => {
    refresh();
    const restore = event => { if (event.persisted) refresh(); };
    window.addEventListener("pageshow", restore);

    return () => {
      request.current?.abort();
      window.removeEventListener("pageshow", restore);

    };
  }, []);

  async function logout() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setState(null);
    try {
      const response = await fetch("/auth/logout", {
        method: "POST", signal: controller.signal, headers: { "X-CSRF-Token": csrf() || "" }, redirect: "error", cache: "no-store",
      });
      if (response.status !== 204) throw new Error();
      setState({ authenticated: false });
      setMessage("Signed out.");
    } catch {
      if (controller.signal.aborted) return;
      setState({ unavailable: true });
      setMessage("Sign-out could not be confirmed. Check your session and retry.");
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
        <button onClick={refresh}>Check session</button>
        <Link href="/overview">Admin token sign-in</Link><Link href="/">Reviewer token sign-in</Link>
      </section> : state.authenticated ?
      <section className="panel connection">
        <h2>{state.organization}</h2>
        <p>{state.role === "ADMIN" ? "Administrator" : "Reviewer"} - Read-only preview</p>
        <p>Pending approvals <strong>{state.pending}</strong></p>
        {state.role === "ADMIN" && <p>Active agents <strong>{state.agents}</strong></p>}
        <button onClick={refresh}>Refresh</button>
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
