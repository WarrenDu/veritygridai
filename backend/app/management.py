from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from secrets import token_urlsafe
from typing import Annotated, Any, Literal

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator
from sqlalchemy import func, literal, select, union_all, update
from sqlalchemy.orm import Session

from .audit import append_audit
from .controls import read_organization_control
from .credentials import CredentialOptions, Scope, grant_snapshot, issue_grant
from .db import get_db, get_write_db
from .evaluation import run_evaluation
from .models import (
    Agent, ApprovalRequest, AuditRecord, CredentialGrant, DownstreamRefund, ExecutionRecord, Organization, OrganizationControl, Policy,
    RegisteredTool, VerificationDecision, utcnow,
)
from .operators import bearer, require_operator
from .policies import PolicyEngine, RefundPolicy, active_refund_policies
from .refund_spending import RefundSpending, utc_midnight
from .tool_registry import get_contract, resolve_tool
from .task_contracts import (
    RefundTaskVerificationV1, TaskContractDescription, TaskVerificationResult,
    get_task_contract, verify_refund_task,
)


router = APIRouter(prefix="/api/v1", tags=["Developer infrastructure"])
Auth = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
ReadDB = Annotated[Session, Depends(get_db)]
WriteDB = Annotated[Session, Depends(get_write_db, scope="function")]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


@router.get("/task-contracts/{contract_id}/versions/{version}", response_model=TaskContractDescription)
def read_task_contract(
    contract_id: str, version: int, organization_id: str, auth: Auth,
) -> TaskContractDescription:
    require_operator(organization_id, "ADMIN", auth)
    return require_task_contract(contract_id, version)


def require_task_contract(contract_id: str, version: int) -> TaskContractDescription:
    contract = get_task_contract(contract_id, version)
    if contract is None:
        raise HTTPException(404, "Task contract version not found")
    return contract


@router.post("/task-contracts/{contract_id}/versions/{version}/verify", response_model=TaskVerificationResult)
def verify_task_contract(
    contract_id: str, version: int, organization_id: str, task: RefundTaskVerificationV1,
    auth: Auth, db: ReadDB,
) -> TaskVerificationResult:
    require_operator(organization_id, "ADMIN", auth)
    contract = require_task_contract(contract_id, version)
    return verify_refund_task(db, organization_id, task, contract)


@router.post("/evaluations/synthetic-refund")
def evaluate_synthetic_refunds(organization_id: str, auth: Auth) -> dict:
    require_operator(organization_id, "ADMIN", auth)
    return run_evaluation()


class PolicyPublication(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,49}$")
    rules: RefundPolicy


class PolicyPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str = Field(min_length=1, max_length=200)
    parameters: dict[str, Any]
    rules: RefundPolicy


class ReviewComment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comment: str | None = Field(default=None, max_length=1000)


class OperatorReason(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=1000)]

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Reason cannot contain a null character")
        return value


class EmergencyControlChange(OperatorReason):
    pass


class OrganizationControlResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    organization_id: str
    execution_paused: bool
    version: int
    updated_at: datetime
    operator_id: str | None
    reason: str | None

    @field_validator("updated_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


@router.get("/refund-holds")
def list_refund_holds(
    organization_id: str, auth: Auth, db: ReadDB, limit: Limit = 50, offset: Offset = 0,
    agent_id: Annotated[str | None, Query(min_length=1, max_length=36)] = None,
) -> list[dict]:
    require_operator(organization_id, "ADMIN", auth)
    query = select(DownstreamRefund).where(DownstreamRefund.organization_id == organization_id)
    if agent_id is not None:
        query = query.where(DownstreamRefund.agent_id == agent_id)
    holds = db.scalars(
        query.order_by(DownstreamRefund.reserved_at, DownstreamRefund.id).offset(offset).limit(limit)
    )
    return [{
        "operation_id": hold.id,
        "agent_id": hold.agent_id,
        "adapter_id": hold.adapter_id,
        "order_id": hold.order_id,
        "amount": hold.amount,
        "decision_id": hold.decision_id,
        "reserved_at": hold.reserved_at.replace(tzinfo=timezone.utc),
    } for hold in holds]


def require_control(db: Session, organization_id: str) -> OrganizationControl:
    control = read_organization_control(db, organization_id)
    if control is not None:
        return control
    if db.get(Organization, organization_id) is None:
        raise HTTPException(404, "Organization not found")
    raise HTTPException(503, "Organization execution controls are unavailable")


class ToolStateChange(OperatorReason):
    registration_id: str = Field(min_length=1, max_length=36)
    tool_version: str = Field(min_length=1, max_length=50)
    expected_version: int = Field(strict=True, ge=1)
    active: bool = Field(strict=True)


def tool_snapshot(db: Session, control: OrganizationControl) -> dict:
    registrations = db.scalars(select(RegisteredTool).filter_by(
        organization_id=control.organization_id,
    ).order_by(RegisteredTool.name))
    tools = []
    for registration in registrations:
        contract = get_contract(registration.name, registration.version)
        tools.append({
            "id": registration.id, "name": registration.name, "tool_version": registration.version,
            "active": registration.active, "supported": contract is not None,
            "permission": contract.name if contract else None,
            "side_effect": contract.side_effect.value if contract else None,
        })
    return {"organization_id": control.organization_id, "version": control.version,
            "execution_paused": control.execution_paused, "tools": tools}


@router.get("/organizations/{organization_id}/tools")
def organization_tools(organization_id: str, auth: Auth, db: ReadDB) -> dict:
    require_operator(organization_id, "ADMIN", auth)
    return tool_snapshot(db, require_control(db, organization_id))


@router.put("/organizations/{organization_id}/tools")
def set_tool_state(organization_id: str, payload: ToolStateChange, auth: Auth, db: WriteDB) -> dict:
    operator_id = require_operator(organization_id, "ADMIN", auth) or "demo-admin"
    control = require_control(db, organization_id)
    tool = db.scalar(select(RegisteredTool).filter_by(id=payload.registration_id, organization_id=organization_id))
    if tool is None:
        raise HTTPException(404, "Tool registration not found")
    if control.version != payload.expected_version or tool.version != payload.tool_version:
        raise HTTPException(409, "Organization settings or tool contract changed. Refresh and review the registration.")
    if payload.active and get_contract(tool.name, tool.version) is None:
        raise HTTPException(409, "This tool version is unsupported and cannot be enabled.")
    if tool.active != payload.active:
        previous = tool.active
        tool.active = payload.active
        # Advancing the control version prevents old approvals from reviving after re-enablement.
        control.version += 1
        control.updated_at = utcnow()
        control.operator_id = operator_id
        control.reason = payload.reason
        append_audit(db, organization_id, {
            "event": "tool_registration_changed", "registration_id": tool.id,
            "tool_name": tool.name, "tool_version": tool.version,
            "previous_active": previous, "active": tool.active,
            "version": control.version, "reason": payload.reason,
        }, operator_id=operator_id)
    return tool_snapshot(db, control)


def change_execution_pause(
    db: Session, organization_id: str, paused: bool, reason: str, operator_id: str,
) -> OrganizationControl:
    control = require_control(db, organization_id)
    previous = control.execution_paused
    if previous == paused:
        return control

    control.execution_paused = paused
    control.version += 1
    control.updated_at = utcnow()
    control.operator_id = operator_id
    control.reason = reason
    append_audit(db, organization_id, {
        "event": "organization_execution_control_changed",
        "organization_id": organization_id,
        "previous_execution_paused": previous,
        "execution_paused": paused,
        "version": control.version,
        "reason": reason,
        "timestamp": control.updated_at.isoformat(),
    }, operator_id=operator_id)
    return control


@router.get("/organizations/{organization_id}/controls", response_model=OrganizationControlResponse)
def organization_controls(organization_id: str, auth: Auth, db: ReadDB) -> OrganizationControl:
    require_operator(organization_id, "ADMIN", auth)
    return require_control(db, organization_id)


@router.post("/organizations/{organization_id}/pause", response_model=OrganizationControlResponse)
def pause_organization(
    organization_id: str, payload: EmergencyControlChange, auth: Auth, db: WriteDB,
) -> OrganizationControl:
    operator_id = require_operator(organization_id, "ADMIN", auth) or "demo-admin"
    return change_execution_pause(db, organization_id, True, payload.reason, operator_id)


@router.post("/organizations/{organization_id}/resume", response_model=OrganizationControlResponse)
def resume_organization(
    organization_id: str, payload: EmergencyControlChange, auth: Auth, db: WriteDB,
) -> OrganizationControl:
    operator_id = require_operator(organization_id, "ADMIN", auth) or "demo-admin"
    return change_execution_pause(db, organization_id, False, payload.reason, operator_id)


def find_agent(db: Session, organization_id: str, agent_id: str) -> Agent:
    agent = db.scalar(select(Agent).filter_by(id=agent_id, organization_id=organization_id))
    if agent is None:
        raise HTTPException(404, "Agent not found")
    return agent


def agent_details(agent: Agent) -> dict:
    return {
        "id": agent.id, "organization_id": agent.organization_id, "name": agent.name,
        "active": agent.active and agent.disabled_at is None, "disabled_at": agent.disabled_at,
    }


@router.get("/agents")
def list_agents(
    organization_id: str, auth: Auth, db: ReadDB, limit: Limit = 50, offset: Offset = 0,
    credential_status: Literal["expired", "expiring", "legacy"] | None = None,
) -> list[dict]:
    require_operator(organization_id, "ADMIN", auth)
    query = select(Agent).where(Agent.organization_id == organization_id)
    if credential_status is not None:
        query = query.outerjoin(CredentialGrant, CredentialGrant.agent_id == Agent.id).where(
            Agent.active.is_(True), Agent.disabled_at.is_(None),
        )
        now = utcnow()
        if credential_status == "legacy":
            query = query.where(CredentialGrant.agent_id.is_(None))
        elif credential_status == "expired":
            query = query.where(CredentialGrant.expires_at <= now)
        else:
            query = query.where(CredentialGrant.expires_at > now,
                                CredentialGrant.expires_at <= now + timedelta(hours=24))
    agents = db.scalars(query.order_by(Agent.id).limit(limit).offset(offset))
    return [agent_details(agent) for agent in agents]


class CredentialStatus(BaseModel):
    status: Literal["ACTIVE", "EXPIRED", "DISABLED", "LEGACY"]
    scopes: list[Scope] | None
    expires_at: datetime | None
    checked_at: datetime


@router.get("/agents/{agent_id}/credential-status")
def credential_status(
    agent_id: str, organization_id: str, response: Response, auth: Auth, db: ReadDB,
) -> CredentialStatus:
    require_operator(organization_id, "ADMIN", auth)
    row = db.execute(
        select(Agent.active, Agent.disabled_at, CredentialGrant.scopes, CredentialGrant.expires_at)
        .outerjoin(CredentialGrant, CredentialGrant.agent_id == Agent.id)
        .where(Agent.organization_id == organization_id, Agent.id == agent_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "Agent not found")
    response.headers["Cache-Control"] = "no-store"
    now = utcnow()
    expiry = row.expires_at
    if expiry is not None and expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    if not row.active or row.disabled_at is not None:
        status = "DISABLED"
    elif expiry is None:
        status = "LEGACY"
    elif expiry <= now:
        status = "EXPIRED"
    else:
        status = "ACTIVE"
    return CredentialStatus(status=status, scopes=row.scopes, expires_at=expiry, checked_at=now)


class RefundBudgetPeriod(BaseModel):
    spent: Decimal
    reserved: Decimal
    limit: Decimal | None
    remaining: Decimal | None
    resets_at: datetime


class AgentRefundBudget(BaseModel):
    as_of: datetime
    policy_version: str | None
    policy_status: Literal["ACTIVE", "NO_POLICY", "MULTIPLE_POLICIES", "INVALID_POLICY"]
    daily: RefundBudgetPeriod
    monthly: RefundBudgetPeriod


def budget_period(spent: Decimal, reserved: Decimal, limit: Decimal | None, resets_at: datetime) -> RefundBudgetPeriod:
    remaining = max(Decimal(0), limit - spent - reserved) if limit is not None else None
    return RefundBudgetPeriod(spent=spent, reserved=reserved, limit=limit, remaining=remaining, resets_at=resets_at)


SharedLimit = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=2)]


class SharedBudgetChange(OperatorReason):
    expected_version: int | None = Field(default=None, strict=True, ge=1)
    daily_limit: SharedLimit | None
    monthly_limit: SharedLimit | None


class SharedBudget(BaseModel):
    version: int
    as_of: datetime
    daily: RefundBudgetPeriod
    monthly: RefundBudgetPeriod


def shared_snapshot(db: Session, control: OrganizationControl) -> SharedBudget:
    spent, held = refund_totals(db, control.organization_id)
    daily = Decimal(control.daily_refund_limit) if control.daily_refund_limit is not None else None
    monthly = Decimal(control.monthly_refund_limit) if control.monthly_refund_limit is not None else None
    return SharedBudget(
        version=control.version,
        as_of=spent.as_of,
        daily=budget_period(spent.daily, held.daily, daily, spent.daily_reset),
        monthly=budget_period(spent.monthly, held.monthly, monthly, spent.monthly_reset),
    )


@router.get("/organizations/{organization_id}/budget")
def organization_budget(organization_id: str, auth: Auth, db: ReadDB) -> SharedBudget:
    require_operator(organization_id, "ADMIN", auth)
    return shared_snapshot(db, require_control(db, organization_id))


class ActivityDay(BaseModel):
    date: date
    allowed: int = 0
    blocked: int = 0
    review: int = 0


class OperatorOverview(BaseModel):
    activity: list[ActivityDay]
    active_agents: int
    pending_approvals: int
    execution_paused: bool
    budget: SharedBudget


@router.get("/organizations/{organization_id}/overview")
def operator_overview(
    organization_id: str, auth: Auth, db: ReadDB, response: Response, days: int = 7,
) -> OperatorOverview:
    require_operator(organization_id, "ADMIN", auth)
    if days not in (7, 30):
        raise HTTPException(422, "Choose 7 or 30 UTC days")
    response.headers["Cache-Control"] = "no-store"
    control = require_control(db, organization_id)
    budget = shared_snapshot(db, control)
    now = budget.as_of
    first = now.date() - timedelta(days=days - 1)
    day = func.date(VerificationDecision.created_at)
    decision = VerificationDecision.decision
    counts = db.execute(select(day, decision, func.count()).where(
        VerificationDecision.organization_id == organization_id,
        VerificationDecision.created_at >= utc_midnight(first),
        VerificationDecision.created_at <= now,
    ).group_by(day, decision))
    totals = {(str(day_key), result): count for day_key, result, count in counts}
    activity = []
    for offset in range(days):
        current = first + timedelta(days=offset)
        activity.append(ActivityDay(
            date=current, allowed=totals.get((str(current), "ALLOW"), 0),
            blocked=totals.get((str(current), "BLOCK"), 0),
            review=totals.get((str(current), "REQUIRE_APPROVAL"), 0),
        ))
    return OperatorOverview(
        activity=activity, budget=budget, execution_paused=control.execution_paused,
        active_agents=db.scalar(select(func.count()).select_from(Agent).where(
            Agent.organization_id == organization_id, Agent.active.is_(True), Agent.disabled_at.is_(None),
        )),
        pending_approvals=db.scalar(select(func.count()).select_from(ApprovalRequest).where(
            ApprovalRequest.organization_id == organization_id, ApprovalRequest.status == "PENDING",
            ApprovalRequest.expires_at > now,
        )),
    )


@router.put("/organizations/{organization_id}/budget")
def replace_organization_budget(
    organization_id: str, payload: SharedBudgetChange, auth: Auth, db: WriteDB,
) -> SharedBudget:
    operator_id = require_operator(organization_id, "ADMIN", auth) or "demo-admin"
    control = require_control(db, organization_id)
    if payload.expected_version is not None and payload.expected_version != control.version:
        raise HTTPException(409, "Organization settings changed. Cancel and refresh before editing again.")
    daily = format(payload.daily_limit, ".2f") if payload.daily_limit is not None else None
    monthly = format(payload.monthly_limit, ".2f") if payload.monthly_limit is not None else None
    previous = (control.daily_refund_limit, control.monthly_refund_limit)
    if previous != (daily, monthly):
        control.daily_refund_limit = daily
        control.monthly_refund_limit = monthly
        control.version += 1
        control.updated_at = utcnow()
        control.operator_id = operator_id
        control.reason = payload.reason
        append_audit(db, organization_id, {
            "event": "organization_refund_budget_changed", "version": control.version,
            "previous_daily_limit": previous[0], "previous_monthly_limit": previous[1],
            "daily_limit": daily, "monthly_limit": monthly, "reason": payload.reason,
        }, operator_id=operator_id)
    return shared_snapshot(db, control)


@router.get("/agents/{agent_id}/budget", response_model=AgentRefundBudget)
def agent_refund_budget(agent_id: str, organization_id: str, auth: Auth, db: ReadDB) -> AgentRefundBudget:
    require_operator(organization_id, "ADMIN", auth)
    find_agent(db, organization_id, agent_id)
    spending, reserved = refund_totals(db, organization_id, agent_id)
    return agent_budget_snapshot(db, organization_id, agent_id, spending, reserved)


def refund_totals(
    db: Session, organization_id: str, agent_id: str | None = None,
) -> tuple[RefundSpending, RefundSpending]:
    spending = RefundSpending(utcnow())
    reserved = RefundSpending(spending.as_of)
    start = utc_midnight(spending.month_start)
    end = spending.daily_reset
    executions = select(
        func.coalesce(
            ExecutionRecord.result["tool_result"]["amount"].as_string(),
            ExecutionRecord.result["amount"].as_string(),
        ),
        ExecutionRecord.created_at,
        literal(False),
    ).where(
        ExecutionRecord.organization_id == organization_id,
        ExecutionRecord.tool_name == "issue_refund",
        ExecutionRecord.status == "SUCCEEDED",
        ExecutionRecord.created_at >= start,
        ExecutionRecord.created_at < end,
    )
    holds = select(DownstreamRefund.amount, DownstreamRefund.reserved_at, literal(True)).where(
        DownstreamRefund.organization_id == organization_id,
        DownstreamRefund.reserved_at >= start,
        DownstreamRefund.reserved_at < end,
    )
    if agent_id is not None:
        executions = executions.where(ExecutionRecord.agent_id == agent_id)
        holds = holds.where(DownstreamRefund.agent_id == agent_id)
    # Read posted refunds and holds together so reconciliation cannot count one twice.
    for amount, created_at, is_reserved in db.execute(union_all(executions, holds)):
        (reserved if is_reserved else spending).add(Decimal(amount), created_at)
    return spending, reserved


def agent_budget_snapshot(
    db: Session, organization_id: str, agent_id: str, spending: RefundSpending, reserved: RefundSpending,
) -> AgentRefundBudget:
    policies = active_refund_policies(db, organization_id, agent_id)
    version = None
    rules = None
    if len(policies) == 1:
        version = policies[0].version
        try:
            rules = RefundPolicy.model_validate(policies[0].rules)
            status = "ACTIVE"
        except ValidationError:
            status = "INVALID_POLICY"
    else:
        status = "MULTIPLE_POLICIES" if policies else "NO_POLICY"
    return AgentRefundBudget(
        as_of=spending.as_of, policy_version=version, policy_status=status,
        daily=budget_period(spending.daily, reserved.daily, rules.daily_limit if rules else None, spending.daily_reset),
        monthly=budget_period(spending.monthly, reserved.monthly, rules.monthly_limit if rules else None, spending.monthly_reset),
    )


@router.get("/agents/{agent_id}/activity")
def agent_activity(
    agent_id: str, organization_id: str, auth: Auth, db: ReadDB, limit: Limit = 50, offset: Offset = 0,
    kind: Literal["verification", "approval", "execution", "credential"] | None = None,
    tool_name: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
) -> list[dict]:
    require_operator(organization_id, "ADMIN", auth)
    find_agent(db, organization_id, agent_id)
    decisions = select(
        VerificationDecision.id, literal("verification").label("kind"), VerificationDecision.created_at,
        VerificationDecision.decision.label("outcome"), VerificationDecision.tool_name,
    ).where(VerificationDecision.organization_id == organization_id, VerificationDecision.agent_id == agent_id)
    approvals = select(
        ApprovalRequest.id, literal("approval"), ApprovalRequest.created_at, ApprovalRequest.status,
        ApprovalRequest.tool_name,
    ).where(ApprovalRequest.organization_id == organization_id, ApprovalRequest.agent_id == agent_id)
    executions = select(
        ExecutionRecord.id, literal("execution"), ExecutionRecord.created_at, ExecutionRecord.status,
        ExecutionRecord.tool_name,
    ).where(ExecutionRecord.organization_id == organization_id, ExecutionRecord.agent_id == agent_id)
    event = AuditRecord.payload["event"].as_string()
    credentials = select(
        AuditRecord.id, literal("credential"), AuditRecord.created_at, event, literal(None),
    ).where(
        AuditRecord.organization_id == organization_id,
        AuditRecord.payload["agent_id"].as_string() == agent_id,
        event.in_(("agent_registered", "agent_credential_rotated", "agent_disabled")),
    )
    activity = union_all(decisions, approvals, executions, credentials).subquery()
    query = select(activity)
    if kind is not None:
        query = query.where(activity.c.kind == kind)
    if tool_name is not None:
        query = query.where(activity.c.tool_name == tool_name)
    rows = db.execute(query.order_by(
        activity.c.created_at.desc(), activity.c.kind, activity.c.id,
    ).limit(limit).offset(offset)).mappings()
    return [dict(row) for row in rows]


@router.post("/agents/{agent_id}/rotate")
def rotate_agent(
    agent_id: str, organization_id: str, response: Response, auth: Auth, db: WriteDB,
    options: CredentialOptions | None = None,
) -> dict:
    operator_id = require_operator(organization_id, "ADMIN", auth)
    agent = find_agent(db, organization_id, agent_id)
    if not agent.active or agent.disabled_at is not None:
        raise HTTPException(409, "Agent is disabled")
    existing = db.get(CredentialGrant, agent.id)
    previous = grant_snapshot(existing) if existing is not None else None
    credential = token_urlsafe(32)
    agent.credential_hash = bcrypt.hashpw(credential.encode(), bcrypt.gensalt()).decode()
    grant = issue_grant(db, agent.id, options or CredentialOptions())
    append_audit(db, organization_id, {
        "event": "agent_credential_rotated", "agent_id": agent.id,
        "previous_grant": previous, "grant": grant_snapshot(grant),
    }, operator_id=operator_id)
    response.headers["Cache-Control"] = "no-store"
    return {**agent_details(agent), "credential": credential, "scopes": grant.scopes, "expires_at": grant.expires_at}


@router.post("/agents/{agent_id}/disable")
def disable_agent(agent_id: str, organization_id: str, auth: Auth, db: WriteDB) -> dict:
    operator_id = require_operator(organization_id, "ADMIN", auth)
    agent = find_agent(db, organization_id, agent_id)
    if agent.active:
        agent.active = False
        agent.disabled_at = utcnow()
        append_audit(db, organization_id, {"event": "agent_disabled", "agent_id": agent.id}, operator_id=operator_id)
    return agent_details(agent)


@router.get("/agents/{agent_id}/policies")
def list_policies(agent_id: str, organization_id: str, auth: Auth, db: ReadDB,
                  limit: Limit = 50, offset: Offset = 0) -> list[dict]:
    require_operator(organization_id, "ADMIN", auth)
    find_agent(db, organization_id, agent_id)
    policies = db.scalars(select(Policy).filter_by(organization_id=organization_id, agent_id=agent_id)
                          .order_by(Policy.active.desc(), Policy.version).limit(limit).offset(offset))
    return [{"version": policy.version, "active": policy.active, "rules": policy.rules} for policy in policies]


@router.post("/agents/{agent_id}/policies", status_code=201)
def publish_policy(agent_id: str, organization_id: str, payload: PolicyPublication, auth: Auth, db: WriteDB) -> dict:
    operator_id = require_operator(organization_id, "ADMIN", auth)
    find_agent(db, organization_id, agent_id)
    if db.scalar(select(Policy.id).filter_by(organization_id=organization_id, version=payload.version)):
        raise HTTPException(409, "Policy version already exists")
    if db.scalar(select(Policy.id).filter_by(organization_id=organization_id, agent_id=None, active=True).limit(1)):
        raise HTTPException(409, "An active organization policy already applies")
    db.execute(update(Policy).filter_by(organization_id=organization_id, agent_id=agent_id, active=True)
               .values(active=False))
    rules = payload.rules.stored_rules()
    db.add(Policy(organization_id=organization_id, agent_id=agent_id, version=payload.version,
                  rules=rules, active=True))
    append_audit(db, organization_id, {"event": "policy_published", "agent_id": agent_id, "version": payload.version},
                 operator_id=operator_id)
    return {"version": payload.version, "active": True, "rules": rules}


@router.post("/agents/{agent_id}/policies/preview")
def preview_policy(agent_id: str, organization_id: str, payload: PolicyPreview, auth: Auth, db: ReadDB) -> dict:
    require_operator(organization_id, "ADMIN", auth)
    find_agent(db, organization_id, agent_id)
    tool = resolve_tool(db, organization_id, payload.tool)
    if tool is None:
        result = {"decision": "BLOCK", "reason_codes": ["UNREGISTERED_TOOL"],
                  "explanation": "The tool is not registered or enabled."}
    else:
        policy = Policy(rules=payload.rules.stored_rules())
        result = PolicyEngine().evaluate(policy, agent_id, payload.tool, payload.parameters, version=tool.version)
    return {**result, "mode": "POLICY_PREVIEW"}


def approval_details(approval: ApprovalRequest) -> dict:
    status = approval.status
    if status in ("PENDING", "APPROVED") and approval.consumed_at is None:
        if approval.expires_at.replace(tzinfo=timezone.utc) <= utcnow():
            status = "EXPIRED"
    return {
        "id": approval.id, "agent_id": approval.agent_id, "session_id": approval.session_id,
        "tool_name": approval.tool_name, "parameters": approval.action_parameters,
        "tool_version": approval.tool_version, "side_effect": approval.side_effect,
        "approval_reason": approval.approval_reason,
        "policy_version": approval.policy_version, "status": status,
        "comment": approval.decision_comment, "expires_at": approval.expires_at.replace(tzinfo=timezone.utc),
        "consumed_at": approval.consumed_at, "created_at": approval.created_at.replace(tzinfo=timezone.utc),
    }


@router.get("/approvals")
def list_approvals(organization_id: str, auth: Auth, db: ReadDB,
                   limit: Limit = 50, offset: Offset = 0, pending_only: bool = False) -> list[dict]:
    require_operator(organization_id, "REVIEWER", auth)
    query = select(ApprovalRequest).filter_by(organization_id=organization_id)
    if pending_only:
        query = query.where(ApprovalRequest.status == "PENDING", ApprovalRequest.expires_at > utcnow())
    approvals = db.scalars(query.order_by(ApprovalRequest.created_at.desc(), ApprovalRequest.id)
                           .limit(limit).offset(offset))
    return [approval_details(approval) for approval in approvals]


@router.get("/approvals/{approval_id}")
def get_approval(approval_id: str, organization_id: str, auth: Auth, db: ReadDB) -> dict:
    require_operator(organization_id, "REVIEWER", auth)
    approval = db.scalar(select(ApprovalRequest).filter_by(id=approval_id, organization_id=organization_id))
    if approval is None:
        raise HTTPException(404, "Approval not found")
    policy = db.scalar(select(Policy).filter_by(organization_id=organization_id, version=approval.policy_version))
    return {**approval_details(approval), "policy_rules": policy.rules if policy else None}


@router.post("/approvals/{approval_id}/{review_action}")
def review_approval(
    approval_id: str, review_action: Literal["approve", "reject"], organization_id: str,
    auth: Auth, db: WriteDB, payload: ReviewComment | None = None,
) -> dict:
    operator_id = require_operator(organization_id, "REVIEWER", auth)
    approval = db.scalar(select(ApprovalRequest).filter_by(id=approval_id, organization_id=organization_id))
    if approval is None or approval_details(approval)["status"] != "PENDING":
        raise HTTPException(404, "Approval not found, expired, or already decided")
    approval.status = "APPROVED" if review_action == "approve" else "REJECTED"
    approval.decision_comment = payload.comment if payload else None
    append_audit(db, organization_id, {"event": f"approval_{approval.status.lower()}", "approval_id": approval.id},
                 operator_id=operator_id)
    return approval_details(approval)


@router.get("/audit/records")
def list_audit_records(organization_id: str, auth: Auth, db: ReadDB,
                       limit: Limit = 50, after_sequence: Offset = 0,
                       event: Annotated[str | None, Query(min_length=1, max_length=100)] = None) -> list[dict]:
    require_operator(organization_id, "ADMIN", auth)
    query = select(AuditRecord).filter(
        AuditRecord.organization_id == organization_id, AuditRecord.sequence > after_sequence,
    )
    if event is not None:
        query = query.where(AuditRecord.payload["event"].as_string() == event)
    records = db.scalars(query.order_by(AuditRecord.sequence).limit(limit))
    return [{
        "id": record.id, "sequence": record.sequence, "payload": record.payload,
        "previous_hash": record.previous_hash, "record_hash": record.record_hash,
        "created_at": record.created_at if record.created_at.tzinfo else record.created_at.replace(tzinfo=timezone.utc),
    } for record in records]
