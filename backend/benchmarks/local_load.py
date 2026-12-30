"""Disposable in-process SQLite benchmark. Run from backend with python -m benchmarks.local_load."""

import argparse
import asyncio
from collections import Counter
import json
from math import ceil
import os
from pathlib import Path
from secrets import token_urlsafe
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, process_time
import tracemalloc

import bcrypt
import httpx
from sqlalchemy import event, func, insert, select
from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeout


def summary(samples, elapsed, cpu):
    timings = sorted(ms for ms, _ in samples)
    errors = Counter(error for _, error in samples if error)
    return {
        "requests": len(samples), "requests_per_second": round(len(samples) / elapsed, 2),
        "elapsed_s": round(elapsed, 3), "process_cpu_s": round(cpu, 3),
        "latency_ms": {f"p{p}": round(timings[ceil(len(samples) * p / 100) - 1], 2) for p in (50, 95, 99)},
        "errors": dict(errors), "error_rate": sum(errors.values()) / len(samples),
    }


async def metrics(client, admin, size, rounds):
    from app.main import SessionLocal, VerificationDecision, engine

    with SessionLocal.begin() as db:
        for org in ("demo-org", "other"):
            db.execute(insert(VerificationDecision), [
                dict(organization_id=org, agent_id="fixture", session_id="fixture", tool_name="issue_refund",
                     action_parameters={"order_id": "ORDER-1024", "amount": "5.00"}, policy_version="v1",
                     decision="ALLOW" if org == "demo-org" else "BLOCK", reason_codes=["FIXTURE"],
                     explanation="Synthetic decision", latency_ms=4) for _ in range(size)
            ])

    plans = []

    def explain(conn, cursor, statement, parameters, context, many):
        if "FROM verification_decisions" in statement:
            cursor.execute("EXPLAIN QUERY PLAN " + statement, parameters)
            plans.extend(row[-1] for row in cursor.fetchall())

    async def request():
        start = perf_counter()
        response = await client.get("/api/v1/metrics", params={"organization_id": "demo-org"},
                                    headers={"Authorization": f"Bearer {admin}"})
        body = response.raise_for_status().json()
        if body["total_verification_requests"] != size or body["allowed_actions"] != size:
            raise RuntimeError("Incorrect tenant metrics")
        return (perf_counter() - start) * 1000, None

    event.listen(engine, "before_cursor_execute", explain)
    await request()
    event.remove(engine, "before_cursor_execute", explain)
    start, cpu = perf_counter(), process_time()
    samples = [await request() for _ in range(rounds)]
    report = summary(samples, perf_counter() - start, process_time() - cpu)
    tracemalloc.start()
    await request()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return dict(report, rows_per_tenant=size, query_plan=plans, peak_python_bytes=peak)


async def agents(client, endpoint, count, rounds):
    from app.audit import verified_audit_head
    from app.main import Agent, Policy, RegisteredTool, SessionLocal, VerificationDecision, create_organization

    # One synthetic credential per tenant keeps fixture creation out of the timed burst.
    tenants = {"allow": token_urlsafe(32), "deny": token_urlsafe(32)}
    with SessionLocal.begin() as db:
        for name, credential in tenants.items():
            create_organization(db, name, name)
            digest = bcrypt.hashpw(credential.encode(), bcrypt.gensalt()).decode()
            db.add(RegisteredTool(organization_id=name, name="issue_refund"))
            db.add(Policy(organization_id=name, version="v1", rules={
                "allow_tools": ["issue_refund"], "deny_tools": ["issue_refund"] if name == "deny" else [],
                "daily_limit": "500", "approval_threshold": "100",
            }))
            for i in range(count // 2):
                db.add(Agent(id=f"{name}-{i}", name=f"agent-{i}", organization_id=name, credential_hash=digest))

    async def request(i):
        name = "allow" if i % 2 == 0 else "deny"
        start = perf_counter()
        try:
            response = await client.post(
                f"/api/v1/{endpoint}", headers={"Authorization": f"Bearer {tenants[name]}"},
                json={"organization_id": name, "agent_id": f"{name}-{i // 2}",
                      "session_id": f"load-{i}", "tool_name": "issue_refund",
                      "parameters": {"order_id": "ORDER-1024", "amount": "5.00"}},
            )
        except PoolTimeout:
            return (perf_counter() - start) * 1000, "pool_timeout"
        except OperationalError as exc:
            return (perf_counter() - start) * 1000, getattr(exc.orig, "sqlite_errorname", "database_error")
        error = None
        if response.status_code != 200:
            error = str(response.status_code)
        else:
            body = response.json()
            if body["decision"] != ("ALLOW" if name == "allow" else "BLOCK"):
                error = "wrong_decision"
            elif ("decision_id" in body) != (endpoint == "verify"):
                error = "wrong_evidence"
        return (perf_counter() - start) * 1000, error

    samples = []
    start, cpu = perf_counter(), process_time()
    for _ in range(rounds):
        samples.extend(await asyncio.gather(*(request(i) for i in range(count))))
    report = summary(samples, perf_counter() - start, process_time() - cpu)
    with SessionLocal() as db:
        for name in tenants:
            head = verified_audit_head(db, name)
            decisions = db.scalar(select(func.count()).select_from(VerificationDecision).where(
                VerificationDecision.organization_id == name))
            expected = count // 2 * rounds if endpoint == "verify" else 0
            if head is None or head[0] != expected or decisions != expected:
                report["errors"][f"{name}_evidence_mismatch"] = 1
    return dict(report, agents=count)


async def run(args):
    if "app.config" in sys.modules:
        raise RuntimeError("Run in a fresh process")
    with TemporaryDirectory() as tmp:
        for key in list(os.environ):
            if key.startswith("VERITYGRID_"):
                del os.environ[key]
        admin = token_urlsafe(32)
        os.environ.update(VERITYGRID_DATABASE_URL="sqlite:///" + (Path(tmp) / "load.db").as_posix(),
                          VERITYGRID_DEMO_ADMIN_TOKEN=admin)
        from app.main import app, engine

        try:
            transport = httpx.ASGITransport(app=app)
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=transport, base_url="http://fixture", trust_env=False,
            ) as client:
                if args.endpoint == "metrics":
                    return await metrics(client, admin, args.rows, args.rounds)
                return await agents(client, args.endpoint, args.agents, args.rounds)
        finally:
            engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("endpoint", choices=["metrics", "simulate", "verify"])
    parser.add_argument("--agents", type=int, choices=[10, 50, 100], default=10)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--rows", type=int, default=10000)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 100 or not 1 <= args.rows <= 100000:
        parser.error("Use 1–100 rounds and 1–100000 rows per tenant")
    result = asyncio.run(run(args))
    print(json.dumps({"endpoint": args.endpoint, **result}, sort_keys=True))
    sys.exit(1 if result["errors"] else 0)
