import bcrypt
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session

from .audit import verify_audit_chain
from .db import Base, engine, get_db
from .environment import SyntheticRefundEnvironment
from .gateway import Gateway
from .models import (
    Agent,
    ApprovalRequest,
    Organization,
    Policy,
    RegisteredTool,
    VerificationDecision,
)
from .schemas import AgentCreate, ExecutionRequest, VerificationRequest

app = FastAPI(title="VerityGrid AI", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_environment = SyntheticRefundEnvironment()


@app.on_event("startup")
def startup() -> None:
    Base.metadata.create_all(bind=engine)
    db = next(get_db())
    try:
        org = db.query(Organization).filter(Organization.id == "demo-org").first()
        if org is None:
            org = Organization(id="demo-org", name="Synthetic Demonstration Organization")
            db.add(org)
            db.commit()

            permitted = Agent(
                id="agent-permitted",
                organization_id=org.id,
                name="Permitted Refund Agent",
                credential_hash=bcrypt.hashpw(b"demo-secret-key-123456", bcrypt.gensalt()).decode("utf-8"),
                active=True,
            )
            unauthorized = Agent(
                id="agent-unauthorized",
                organization_id=org.id,
                name="Restricted Refund Agent",
                credential_hash=bcrypt.hashpw(b"demo-secret-key-123456", bcrypt.gensalt()).decode("utf-8"),
                active=True,
            )
            approval = Agent(
                id="agent-approval",
                organization_id=org.id,
                name="Approval Refund Agent",
                credential_hash=bcrypt.hashpw(b"demo-secret-key-123456", bcrypt.gensalt()).decode("utf-8"),
                active=True,
            )
            db.add_all([permitted, unauthorized, approval])
            db.add(RegisteredTool(organization_id=org.id, name="issue_refund", active=True))
            db.add_all([
                Policy(
                    organization_id=org.id,
                    version="demo-permitted-v1",
                    agent_id=permitted.id,
                    rules={"allow_tools": ["issue_refund"], "deny_tools": [], "daily_limit": "500.00", "approval_threshold": "100.00"},
                    active=True,
                ),
                Policy(
                    organization_id=org.id,
                    version="demo-restricted-v1",
                    agent_id=unauthorized.id,
                    rules={"allow_tools": [], "deny_tools": ["issue_refund"], "daily_limit": "500.00", "approval_threshold": "100.00"},
                    active=True,
                ),
                Policy(
                    organization_id=org.id,
                    version="demo-approval-v1",
                    agent_id=approval.id,
                    rules={"allow_tools": ["issue_refund"], "deny_tools": [], "daily_limit": "5000.00", "approval_threshold": "100.00"},
                    active=True,
                ),
            ])
            db.commit()
    finally:
        db.close()


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "veritygrid-backend"}


@app.post("/api/v1/agents")
def register_agent(payload: AgentCreate, db: Session = Depends(get_db)) -> dict:
    if db.query(Organization).filter(Organization.id == payload.organization_id).first() is None:
        raise HTTPException(status_code=404, detail="Organization not found")
    agent = Agent(
        organization_id=payload.organization_id,
        name=payload.name,
        credential_hash=bcrypt.hashpw(payload.credential.encode("utf-8"), bcrypt.gensalt()).decode("utf-8"),
        active=True,
    )
    db.add(agent)
    db.commit()
    db.refresh(agent)
    return {"id": agent.id, "organization_id": agent.organization_id, "name": agent.name, "active": agent.active}


@app.post("/api/v1/verify")
def verify(payload: VerificationRequest, db: Session = Depends(get_db)) -> dict:
    return Gateway(db, _environment).verify(
        payload.organization_id,
        payload.agent_id,
        payload.session_id,
        payload.tool_name,
        payload.parameters,
    )


@app.post("/api/v1/execute")
def execute(payload: ExecutionRequest, db: Session = Depends(get_db)) -> dict:
    return Gateway(db, _environment).execute(
        payload.organization_id,
        payload.agent_id,
        payload.session_id,
        payload.credential,
        payload.tool_name,
        payload.parameters,
        payload.idempotency_key,
        payload.approval_id,
    )


@app.post("/api/v1/approvals/{approval_id}/approve")
def approve(approval_id: str, organization_id: str, db: Session = Depends(get_db)) -> dict:
    approval = Gateway(db, _environment).approve(organization_id, approval_id)
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval not found, expired, or already decided")
    return {"id": approval.id, "status": approval.status, "expires_at": approval.expires_at.isoformat()}


@app.get("/api/v1/audit/verify")
def audit_verify(organization_id: str, db: Session = Depends(get_db)) -> dict:
    return {"organization_id": organization_id, "valid": verify_audit_chain(db, organization_id)}


@app.get("/api/v1/metrics")
def metrics(organization_id: str, db: Session = Depends(get_db)) -> dict:
    decisions = db.query(VerificationDecision).filter(VerificationDecision.organization_id == organization_id).all()
    agents = db.query(Agent).filter(Agent.organization_id == organization_id, Agent.active.is_(True)).count()
    pending = db.query(ApprovalRequest).filter(
        ApprovalRequest.organization_id == organization_id,
        ApprovalRequest.status == "PENDING",
    ).count()
    allowed = sum(d.decision == "ALLOW" for d in decisions)
    blocked = sum(d.decision == "BLOCK" for d in decisions)
    approvals = sum(d.decision == "REQUIRE_APPROVAL" for d in decisions)
    average_latency = round(sum(d.latency_ms for d in decisions) / len(decisions), 2) if decisions else 0
    return {
        "total_verification_requests": len(decisions),
        "allowed_actions": allowed,
        "blocked_actions": blocked,
        "pending_approvals": pending,
        "active_agents": agents,
        "security_incidents": blocked,
        "policy_compliance": round((allowed / len(decisions) * 100), 2) if decisions else 100,
        "average_verification_latency_ms": average_latency,
        "human_review_requests": approvals,
        "synthetic_demo": True,
    }
