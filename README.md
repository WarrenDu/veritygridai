# VerityGrid AI

VerityGrid AI is an AI agent verification and enforcement infrastructure prototype. The core gateway authenticates agents, evaluates deterministic policies, requires approvals for sensitive actions, executes synthetic tools only after an allow decision, and writes tamper-evident audit records.

## Phase 1 demonstration

The MVP demonstrates three refund behaviors:

1. Use a fresh demo database for the walkthrough. Keep the server running and use a second PowerShell session for the requests. Copy the reviewer and admin environment variables into that session from the shell used to start the backend. Keep those values with the operator and out of agent configuration.

```powershell
$base = "http://localhost:8000/api/v1"
function Invoke-DemoRefund($role, $amount, $approvalId) {
  $body = @{
    organization_id = "demo-org"
    agent_id = "agent-$role"
    session_id = "session-demo"
    credential = "demo-$role-key-123456"
    tool_name = "issue_refund"
    parameters = @{order_id = "ORDER-1024"; amount = $amount}
    idempotency_key = "refund-demo-$role"
    approval_id = $approvalId
  } | ConvertTo-Json
  Invoke-RestMethod -Method Post -Uri "$base/execute" -ContentType "application/json" -Body $body
}

Invoke-DemoRefund permitted "50.00"
Invoke-DemoRefund unauthorized "50.00"
$pending = Invoke-DemoRefund approval "150.00"
$pending
Invoke-RestMethod -Method Post -Uri "$base/approvals/$($pending.approval_id)/approve?organization_id=demo-org" `
  -Headers @{Authorization = "Bearer $env:VERITYGRID_DEMO_REVIEWER_TOKEN"}
Invoke-DemoRefund approval "150.00" $pending.approval_id

Invoke-RestMethod "$base/audit/verify?organization_id=demo-org" `
  -Headers @{Authorization = "Bearer $env:VERITYGRID_DEMO_ADMIN_TOKEN"}
```

The expected refund statuses are `SUCCEEDED`, `BLOCKED`, and `BLOCKED` with `REQUIRE_APPROVAL` before review. The last refund retry returns `SUCCEEDED` after review. A completed request can be retried with its original action and idempotency key. The server rejects reuse of that key for a different action.

`POST /api/v1/verify` uses an agent bearer credential and returns an advisory decision. To request approval, submit the action to `POST /api/v1/execute`.

## Python SDK

From the repository root, run `python -m pip install ./sdk/python`. With the backend running, set `VERITYGRID_API_KEY` to the demo credential for `agent-permitted`.

```python
import os

from veritygrid import VerityGrid

with VerityGrid(
    api_key=os.environ["VERITYGRID_API_KEY"],
    organization_id="demo-org",
    agent_id="agent-permitted",
    session_id="sdk-demo",
) as client:
    result = client.execute(
        tool="issue_refund",
        parameters={"order_id": "ORDER-1024", "amount": "50.00"},
        idempotency_key="sdk-refund-1024",
    )
    print(result.decision, result.execution_status)
```

`verify()` is advisory. Enforcement requires routing protected actions through `execute()`. If the gateway returns `REQUIRE_APPROVAL`, have an authorized reviewer approve the request, then retry with the returned `approval_id` and the original session, parameters, and idempotency key.

The SDK raises `VerityGridError` for transport errors, HTTP errors, and invalid responses. The timeout is configurable in seconds. After an ambiguous transport failure, retry the same action with its original idempotency key. [HTTPX timeouts](https://www.python-httpx.org/advanced/timeouts/)

Run `python -m pytest -q sdk/python/tests` from the repository root after installing the SDK and backend test dependencies.

## Architecture

- `app/policies.py`: deterministic policy evaluation
- `app/gateway.py`: authentication, verification, approvals, idempotency, and dispatch
- `app/environment.py`: isolated synthetic refund system
- `app/audit.py`: SHA-256 application audit chain
- `app/models.py`: SQLAlchemy persistence models

Verification-only calls do not prevent execution by an external caller. Only `execute` routes operations through the gateway.

## Security boundaries

The MVP is fail-closed for unknown identities, tools, and policies. Model output is not trusted for authorization. Approvals are bound to exact action parameters and expire. Credentials are bcrypt-hashed. The SQLite demonstration uses a single writer transaction for policy evaluation, approval consumption, synthetic spending, and the audit append. Daily limits are per agent and use UTC calendar days. The order balance is tenant scoped. Existing execution records contribute to spending and reject cached retries when they lack the new action binding. Startup rotates the original shared demo credential to the three documented fixtures.

## Local Docker deployment

Set both operator environment variables and run `docker compose up --build`. Compose publishes the backend on local loopback. Its SQLite database lives in the container filesystem and is lost when the container is removed. Reviewer and admin endpoints default to disabled without their respective tokens. This deployment uses public synthetic agent fixtures and is suitable for local development only. See [THREAT_MODEL.md](THREAT_MODEL.md) for limitations and trust boundaries.

## Verification result

The Phase 1 suite passed all 10 tests on Windows with Python 3.12. It checks all three refund paths, reviewer authorization, replay and idempotency, approval expiry, tenant scoping, concurrent spending, audit integrity, and rollback on audit failure. A Hypothesis test checks deny precedence across generated refund amounts. Starlette emitted one deprecation warning for its HTTPX test transport.

The write dependency commits before FastAPI sends the response. [FastAPI dependency scopes](https://fastapi.tiangolo.com/advanced/advanced-dependencies/#dependencies-with-yield-and-scope)
