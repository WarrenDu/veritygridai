# VerityGrid AI

VerityGrid AI is an AI agent verification and enforcement infrastructure prototype. The core gateway authenticates agents, evaluates deterministic policies, requires approvals for sensitive actions, executes synthetic tools only after an allow decision, and writes tamper-evident audit records.

## Phase 1 demonstration

The MVP demonstrates three refund behaviors:

1. Permitted refund: `agent-permitted` may issue a $50 refund.
2. Unauthorized refund: `agent-unauthorized` is denied and the synthetic refund tool is never invoked.
3. Human review: `agent-approval` requests approval for a $150 refund.

All demonstration data is synthetic.

## Windows setup

Requirements: Windows 10/11, Python 3.11+.

```powershell
cd C:\Users\ducdu\veritygridai
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
cd backend
python -m pip install -e ".[test]"
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open:

- Backend: http://localhost:8000
- API documentation: http://localhost:8000/docs
- Frontend target: http://localhost:3000 (not implemented until Phase 4)

## Run tests

```powershell
cd backend
python -m pytest -q
```

## Example API calls

Permitted refund:

```powershell
$body = @{
  organization_id="demo-org"
  agent_id="agent-permitted"
  session_id="session-demo"
  credential="demo-secret-key-123456"
  tool_name="issue_refund"
  parameters=@{order_id="ORDER-1024"; amount="50.00"}
  idempotency_key="refund-demo-1"
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/execute -ContentType "application/json" -Body $body
```

Verify the audit chain:

```powershell
Invoke-RestMethod "http://localhost:8000/api/v1/audit/verify?organization_id=demo-org"
```

## Architecture

- `app/policies.py`: deterministic policy evaluation
- `app/gateway.py`: authentication, verification, approvals, idempotency, and dispatch
- `app/environment.py`: isolated synthetic refund system
- `app/audit.py`: SHA-256 application audit chain
- `app/models.py`: SQLAlchemy persistence models

Verification-only calls do not prevent execution by an external caller. Only `execute` routes operations through the gateway.

## Security boundaries

The MVP is fail-closed for unknown identities, tools, and policies. Model output is not trusted for authorization. Approvals are bound to exact action parameters and expire. Credentials are bcrypt-hashed. The implementation uses SQLite for local development, not as a production database. See [THREAT_MODEL.md](THREAT_MODEL.md) for limitations and trust boundaries.
