from contextlib import asynccontextmanager
import os
from pathlib import Path
from typing import Literal

from anyio import CapacityLimiter, to_thread
import bcrypt
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from sqlalchemy import func, insert, inspect, literal, select, text
from sqlalchemy.orm import Session

from .audit import append_audit, verified_audit_head
from .audit_checkpoints import checkpoint_summary
from .config import settings
from .credentials import grant_snapshot, issue_grant
from .db import Base, SessionLocal, engine, get_db, get_write_db, lock_writes, write_transaction
from .environment import SyntheticRefundEnvironment
from .readiness import Readiness
from .gateway import Gateway
from .models import (
    Agent,
    ApprovalRequest,
    DownstreamRefund,
    ExecutionIntent,
    Organization,
    OrganizationControl,
    OrganizationMembership,
    OperatorSession,
    PendingReviewer,
    SessionGeneration,
    UserIdentity,
    Policy,
    RegisteredTool,
    StripeTestEvent,
    VerificationDecision,
    utcnow,
)
from .schemas import AgentCreate, ExecutionRequest, SimulationResponse, VerificationRequest
from .operators import bearer, deployment_operators, require_operator
from .management import Auth, OperatorReason, ReadDB, router as management_router
from .rate_limit import RateLimiter
from .sandbox_adapter import configured_sandbox
from .stripe_events import configured_receiver, router as stripe_events_router

_environment = SyntheticRefundEnvironment()


@asynccontextmanager
async def lifespan(application: FastAPI):
    application.state.stripe_receiver = configured_receiver()
    application.state.sandbox_refunds = configured_sandbox()
    startup()
    # SQLite admits one writer. Queue verification before borrowing threads or connections.
    application.state.verify_limiter = CapacityLimiter(1) if engine.dialect.name == "sqlite" else None
    application.state.rate_limiter = None
    if not settings.redis_url:
        yield {"readiness": Readiness(engine, None)}
        return
    with Redis.from_url(
        settings.redis_url, socket_connect_timeout=1, socket_timeout=1, retry=Retry(NoBackoff(), 0)
    ) as redis:
        application.state.rate_limiter = RateLimiter(
            redis, settings.rate_limit_requests, settings.rate_limit_window_seconds
        )
        yield {"readiness": Readiness(engine, redis)}


def agent_gateway(request: Request, db: Session) -> Gateway:
    limiter = request.app.state.rate_limiter
    return Gateway(
        db, _environment, check_rate_limit=limiter.check if limiter is not None else None,
        order_status=getattr(request.app.state, "synthetic_order_status", None),
        downstream=request.app.state.sandbox_refunds or getattr(request.app.state, "downstream_refunds", None),
    )


def reject_public_demo_credentials(db: Session) -> None:
    for role in ("permitted", "unauthorized", "approval"):
        agent = db.get(Agent, f"agent-{role}")
        if agent is None or agent.organization_id != "demo-org" or not agent.active or agent.disabled_at is not None:
            continue
        public_tokens = (b"demo-secret-key-123456", f"demo-{role}-key-123456".encode())
        if any(bcrypt.checkpw(token, agent.credential_hash.encode()) for token in public_tokens):
            raise RuntimeError("Deployment mode requires a database without active public demo credentials")


def initialize_sqlite_schema(db: Session) -> None:
    version = db.scalar(text("PRAGMA user_version"))
    if version >= 11:
        return
    if version < 10:
        _initialize_sqlite_v10(db, version)
    schema = inspect(db.connection())
    if schema.has_table("approval_requests"):
        columns = {c["name"] for c in schema.get_columns("approval_requests")}
        for name, size in (("tool_version", 50), ("side_effect", 32), ("approval_reason", 64)):
            if name not in columns:
                db.execute(text(f"ALTER TABLE approval_requests ADD COLUMN {name} VARCHAR({size})"))
    db.execute(text("PRAGMA user_version = 11"))


def _initialize_sqlite_v10(db: Session, version: int) -> None:
    if version in range(1, 10):
        for table in (UserIdentity.__table__, OrganizationMembership.__table__, OperatorSession.__table__,
                      SessionGeneration.__table__, PendingReviewer.__table__):
            table.create(bind=db.connection(), checkfirst=True)
        if version >= 6:
            db.execute(text("PRAGMA user_version = 10"))
            return
    if inspect(db.connection()).has_table("organization_controls"):
        columns = {c["name"] for c in inspect(db.connection()).get_columns("organization_controls")}
        for column in ("daily_refund_limit", "monthly_refund_limit"):
            if column not in columns:
                db.execute(text(f"ALTER TABLE organization_controls ADD COLUMN {column} VARCHAR(32)"))
    if version in (1, 2, 3, 4, 5):
        if version == 1:
            ExecutionIntent.__table__.create(bind=db.connection(), checkfirst=True)
        if version < 3:
            DownstreamRefund.__table__.create(bind=db.connection(), checkfirst=True)
        if version < 4:
            StripeTestEvent.__table__.create(bind=db.connection(), checkfirst=True)
        # Earlier upgrades above may already have created the current tables.
        for table in ("downstream_refunds", "stripe_test_events"):
            columns = {column["name"] for column in inspect(db.connection()).get_columns(table)}
            if "monitor_attempts" not in columns:
                db.execute(text(f"ALTER TABLE {table} ADD COLUMN monitor_attempts INTEGER NOT NULL DEFAULT 0"))
            if "next_check_at" not in columns:
                db.execute(text(f"ALTER TABLE {table} ADD COLUMN next_check_at DATETIME"))
        db.execute(text("PRAGMA user_version = 10"))
        return
    # Initialize legacy SQLite files once. A missing control after this upgrade
    # must remain missing so it cannot silently reset a paused organization.
    Base.metadata.create_all(bind=db.connection())
    existing_control = select(OrganizationControl.organization_id).where(
        OrganizationControl.organization_id == Organization.id
    ).exists()
    db.execute(insert(OrganizationControl).from_select(
        ["organization_id", "execution_paused", "version", "updated_at"],
        select(Organization.id, literal(False), literal(1), literal(utcnow())).where(~existing_control),
    ))
    db.execute(text("PRAGMA user_version = 10"))


def create_organization(db: Session, organization_id: str, name: str) -> Organization:
    organization = Organization(id=organization_id, name=name)
    db.add(organization)
    db.flush()
    db.add(OrganizationControl(organization_id=organization.id))
    return organization


def startup() -> None:
    operators = deployment_operators()
    if os.getenv("VERITYGRID_MODE") == "production" and not any(
        identity.role == "ADMIN" and identity.expires_at > utcnow() for identity in operators or ()
    ):
        raise ValueError("Production requires an unexpired administrator identity")
    db = SessionLocal()
    try:
        lock_writes(db)
        if engine.dialect.name == "sqlite":
            initialize_sqlite_schema(db)
        if operators is not None:
            reject_public_demo_credentials(db)
            for organization_id in sorted({operator.organization_id for operator in operators}):
                if db.get(Organization, organization_id) is None:
                    create_organization(db, organization_id, organization_id)
            db.commit()
            return
        org = db.query(Organization).filter(Organization.id == "demo-org").first()
        if org is None:
            org = create_organization(db, "demo-org", "Synthetic Demonstration Organization")

            permitted = Agent(
                id="agent-permitted",
                organization_id=org.id,
                name="Permitted Refund Agent",
                credential_hash=bcrypt.hashpw(b"demo-permitted-key-123456", bcrypt.gensalt()).decode("utf-8"),
                active=True,
            )
            unauthorized = Agent(
                id="agent-unauthorized",
                organization_id=org.id,
                name="Restricted Refund Agent",
                credential_hash=bcrypt.hashpw(b"demo-unauthorized-key-123456", bcrypt.gensalt()).decode("utf-8"),
                active=True,
            )
            approval = Agent(
                id="agent-approval",
                organization_id=org.id,
                name="Approval Refund Agent",
                credential_hash=bcrypt.hashpw(b"demo-approval-key-123456", bcrypt.gensalt()).decode("utf-8"),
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
        else:
            for role in ("permitted", "unauthorized", "approval"):
                agent = db.get(Agent, f"agent-{role}")
                if (agent and agent.organization_id == org.id
                        and bcrypt.checkpw(b"demo-secret-key-123456", agent.credential_hash.encode())):
                    agent.credential_hash = bcrypt.hashpw(
                        f"demo-{role}-key-123456".encode(), bcrypt.gensalt()
                    ).decode()
            db.commit()
    finally:
        db.close()


_production = os.getenv("VERITYGRID_MODE") == "production"
app = FastAPI(title="VerityGrid AI", version="0.1.0", lifespan=lifespan,
              openapi_url=None if _production else "/openapi.json")
app.include_router(management_router)
app.include_router(stripe_events_router)
if not _production:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Retry-After"],
    )

    @app.get("/playground", include_in_schema=False)
    def verification_playground() -> FileResponse:
        return FileResponse(Path(__file__).with_name("playground.html"), media_type="text/html")


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "service": "veritygrid-backend"}


@app.get("/ready", responses={503: {"description": "Required dependency unavailable"}})
async def ready(request: Request, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    probe = getattr(request.state, "readiness", None)
    if probe is None or not await probe.ready():
        response.status_code = 503
        return {"status": "unavailable"}
    return {"status": "ready"}


@app.post("/api/v1/refund-holds/{operation_id}/{action}")
def recover_refund_hold(
    operation_id: str, action: Literal["reconcile", "replay"], organization_id: str,
    payload: OperatorReason, request: Request, auth: Auth, db: ReadDB,
) -> dict:
    operator_id = require_operator(organization_id, "ADMIN", auth) or "demo-admin"
    result = agent_gateway(request, db).recover_downstream_refund(
        organization_id, operation_id, action, operator_id, payload.reason,
    )
    if result is None:
        raise HTTPException(404, "Refund hold not found")
    if result["execution_status"] == "BLOCKED":
        raise HTTPException(409, result["reason_codes"][0])
    return result


@app.post("/api/v1/refund-executions/{execution_id}/reconcile")
def reconcile_posted_refund(
    execution_id: str, organization_id: str, payload: OperatorReason,
    request: Request, auth: Auth, db: ReadDB,
) -> dict:
    operator_id = require_operator(organization_id, "ADMIN", auth) or "demo-admin"
    result = agent_gateway(request, db).reconcile_posted_refund(
        organization_id, execution_id, operator_id, payload.reason,
    )
    if result is None:
        raise HTTPException(404, "Refund receipt not found")
    if result["execution_status"] == "BLOCKED":
        raise HTTPException(409, result["reason_codes"][0])
    return result


@app.post("/api/v1/agents")
def register_agent(
    payload: AgentCreate, auth: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_write_db, scope="function"),
) -> dict:
    operator_id = require_operator(payload.organization_id, "ADMIN", auth)
    if len(payload.credential.encode()) > 72:
        raise HTTPException(422, "Credential exceeds bcrypt's 72-byte limit")
    if db.query(Organization).filter(Organization.id == payload.organization_id).first() is None:
        raise HTTPException(status_code=404, detail="Organization not found")
    agent = Agent(
        organization_id=payload.organization_id,
        name=payload.name,
        credential_hash=bcrypt.hashpw(payload.credential.encode("utf-8"), bcrypt.gensalt()).decode("utf-8"),
        active=True,
    )
    db.add(agent)
    db.flush()
    grant = issue_grant(db, agent.id, payload.credential_options)
    append_audit(db, agent.organization_id, {
        "event": "agent_registered", "agent_id": agent.id, "grant": grant_snapshot(grant),
    }, operator_id=operator_id)
    return {"id": agent.id, "organization_id": agent.organization_id, "name": agent.name, "active": agent.active}


def verification_gateway(
    payload: VerificationRequest, request: Request, auth: Auth, db: Session, *, scope: Literal["verify", "simulate"],
) -> Gateway:
    gateway = agent_gateway(request, db)
    if auth is None or gateway.authenticate(payload.organization_id, payload.agent_id, auth.credentials, scope) is None:
        raise HTTPException(401, "Agent authentication required", headers={"WWW-Authenticate": "Bearer"})
    return gateway


@app.post("/api/v1/simulate", response_model=SimulationResponse)
def simulate(payload: VerificationRequest, request: Request, auth: Auth) -> dict:
    """Evaluate the active policy without recording a decision or authorizing execution."""
    # Release the connection in this worker even if all other workers are waiting for one.
    with SessionLocal() as db:
        gateway = verification_gateway(payload, request, auth, db, scope="simulate")
        return gateway.simulate(
            payload.organization_id, payload.agent_id, payload.session_id, payload.tool_name, payload.parameters,
        )


@app.post("/api/v1/verify")
async def verify(payload: VerificationRequest, request: Request, auth: Auth) -> dict:
    def record_decision():
        with SessionLocal() as db, write_transaction(db):
            gateway = verification_gateway(payload, request, auth, db, scope="verify")
            return gateway.verify(
                payload.organization_id, payload.agent_id, payload.session_id, payload.tool_name, payload.parameters,
            )

    return await to_thread.run_sync(record_decision, limiter=request.app.state.verify_limiter)


@app.post("/api/v1/execute")
def execute(
    payload: ExecutionRequest, request: Request, db: Session = Depends(get_db, scope="function"),
) -> dict:
    return agent_gateway(request, db).execute(
        payload.organization_id,
        payload.agent_id,
        payload.session_id,
        payload.credential,
        payload.tool_name,
        payload.parameters,
        payload.idempotency_key,
        payload.approval_id,
        request_read_approval=payload.request_read_approval,
    )


@app.get("/api/v1/audit/verify")
def audit_verify(
    organization_id: str, response: Response, auth: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db), include_checkpoint: bool = False,
) -> dict:
    require_operator(organization_id, "ADMIN", auth)
    response.headers["Cache-Control"] = "no-store"
    head = verified_audit_head(db, organization_id)
    result = {"organization_id": organization_id, "valid": head is not None,
              "verified_records": head[0] if head is not None else None}
    if include_checkpoint:
        result["checkpoint"] = checkpoint_summary(db, organization_id)
    return result


@app.get("/api/v1/metrics")
def metrics(
    organization_id: str, auth: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> dict:
    require_operator(organization_id, "ADMIN", auth)
    decision = VerificationDecision.decision
    total, allowed, blocked, approvals, latency = db.execute(
        select(
            func.count(),
            func.count().filter(decision == "ALLOW"),
            func.count().filter(decision == "BLOCK"),
            func.count().filter(decision == "REQUIRE_APPROVAL"),
            func.sum(VerificationDecision.latency_ms),
        ).where(VerificationDecision.organization_id == organization_id)
    ).one()
    agents = db.query(Agent).filter(Agent.organization_id == organization_id, Agent.active.is_(True)).count()
    pending = db.query(ApprovalRequest).filter(
        ApprovalRequest.organization_id == organization_id,
        ApprovalRequest.status == "PENDING",
    ).count()
    return {
        "total_verification_requests": total,
        "allowed_actions": allowed,
        "blocked_actions": blocked,
        "pending_approvals": pending,
        "active_agents": agents,
        "security_incidents": blocked,
        "policy_compliance": round((allowed / total * 100), 2) if total else 100,
        "average_verification_latency_ms": round(latency / total, 2) if total else 0,
        "human_review_requests": approvals,
        "synthetic_demo": True,
    }
