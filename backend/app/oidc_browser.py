"""Review-only browser adapter. Never mounted by app.main."""
import json
from uuid import UUID
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from .models import Agent, ApprovalRequest, utcnow
from .oidc import LOGIN_TTL, LoginFlow
from .rate_limit import LoginRateLimiter
from .reviewers import decide, disable, pending_summary
from .sessions import ABSOLUTE, MutationProof, revoke_or_switch, session_scope

FLOW = "__Host-vg-flow"
SESSION = "__Host-vg-session"
CSRF = "__Host-vg-csrf"
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _cookie(response, name, value, seconds):
    response.set_cookie(name, value, max_age=seconds, secure=True, httponly=name != CSRF,
                        samesite="lax", path="/")


def browser_router(login: LoginFlow, session_factory, *, limiter: LoginRateLimiter) -> APIRouter:
    router = APIRouter(prefix="/auth")
    origin = login.provider.origin

    def check_request(request):
        if request.scope["scheme"] != "https" or request.headers.getlist("host") != [urlsplit(origin).netloc]:
            raise HTTPException(403, "Unexpected dashboard origin", headers=HEADERS)
        # Check the wire representation before the framework collapses duplicate cookies.
        fields = request.headers.getlist("cookie")
        seen = set()
        for field in fields:
            for part in field.split(";"):
                name = part.partition("=")[0].strip()
                if name in (SESSION, CSRF, FLOW):
                    if name in seen or len(fields) != 1:
                        raise HTTPException(400, "Ambiguous authentication cookies", headers=HEADERS)
                    seen.add(name)
        if "authorization" in request.headers:
            raise HTTPException(400, "Conflicting authentication")
        if request.method == "POST" and request.headers.getlist("origin") != [origin]:
            raise HTTPException(403, "Invalid origin")

    def check_quota(request, operation):
        if not request.client or not request.client.host:
            raise HTTPException(503, "Login unavailable", headers=HEADERS)
        try:
            limiter.check(request.client.host, operation)
        except HTTPException as exc:
            exc.headers = {**HEADERS, **(exc.headers or {})}
            raise

    @router.get("/session")
    def status(request: Request):
        check_request(request)
        token = request.cookies.get(SESSION)
        if token is None:
            return JSONResponse({"authenticated": False}, headers=HEADERS)
        try:
            with session_factory() as db, session_scope(db, token) as (org, role, remaining):
                result = {"authenticated": True, "organization": org, "role": role,
                          "expires_in_ms": remaining}
                result["pending"] = db.scalar(select(func.count()).select_from(ApprovalRequest).where(
                    ApprovalRequest.organization_id == org, ApprovalRequest.status == "PENDING",
                    ApprovalRequest.expires_at > utcnow(),
                ))
                if role == "ADMIN":
                    result["reviewer_requests"] = pending_summary(db, org)
                    result["agents"] = db.scalar(select(func.count()).select_from(Agent).where(
                        Agent.organization_id == org, Agent.active.is_(True), Agent.disabled_at.is_(None),
                    ))
        except HTTPException as exc:
            if exc.status_code not in (401, 403):
                raise
            response = JSONResponse({"authenticated": False, "expired": True}, headers=HEADERS)
            for name in (SESSION, CSRF):
                _cookie(response, name, "", 0)
            return response
        return JSONResponse(result, headers=HEADERS)

    @router.post("/login")
    def start(request: Request, organization: str, role: str):
        check_request(request)
        check_quota(request, "start")
        if any(len(request.query_params.getlist(key)) != 1 for key in ("organization", "role")):
            raise HTTPException(400, "Ambiguous login scope", headers=HEADERS)
        if SESSION in request.cookies:
            raise HTTPException(409, "Sign out first")
        try:
            with session_factory() as db:
                url, binding = login.start(db, organization, role)
        except RedisError:
            raise HTTPException(503, "Login unavailable") from None
        response = RedirectResponse(url, status_code=303, headers=HEADERS)
        _cookie(response, FLOW, binding, LOGIN_TTL)
        return response

    @router.get("/callback")
    def callback(request: Request):
        try:
            return complete_callback(request)
        except HTTPException as exc:
            # Error pages also need referrer protection while the URL contains the code.
            exc.headers = {**HEADERS, **(exc.headers or {})}
            raise

    def complete_callback(request):
        check_request(request)
        check_quota(request, "callback")
        params = request.query_params
        if (SESSION in request.cookies or "error" in params
                or any(len(params.getlist(name)) != 1 for name in ("code", "state"))
                or ("iss" in params and params.getlist("iss") != [login.provider.issuer])):
            raise HTTPException(400, "Invalid callback")
        try:
            with session_factory() as db:
                secrets = login.finish(db, browser=request.cookies.get(FLOW, ""),
                                       code=params["code"], state=params["state"])
        except RedisError:
            raise HTTPException(503, "Login unavailable") from None
        response = RedirectResponse(origin + "/sign-in", status_code=303, headers=HEADERS)
        _cookie(response, FLOW, "", 0)
        _cookie(response, SESSION, secrets.token, int(ABSOLUTE.total_seconds()))
        _cookie(response, CSRF, secrets.csrf, int(ABSOLUTE.total_seconds()))
        return response

    def mutation_proof(request):
        check_request(request)
        proofs = request.headers.getlist("x-csrf-token")
        if len(proofs) != 1 or proofs[0] != request.cookies.get(CSRF):
            raise HTTPException(403, "Invalid mutation proof", headers=HEADERS)
        return MutationProof(proofs[0], request.headers["origin"], origin)

    async def reviewer_input(request: Request, *, disabling: bool):
        try:
            proof = mutation_proof(request)
        except HTTPException as exc:
            exc.headers = HEADERS
            raise
        check_quota(request, "reviewer-disable" if disabling else "reviewer-decision")
        if request.query_params or request.headers.getlist("content-type") != ["application/json"]:
            raise HTTPException(400, "Expected a JSON decision", headers=HEADERS)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                raise HTTPException(413, "Decision too large", headers=HEADERS)
            body.extend(chunk)

        def unique_fields(pairs):
            if len(dict(pairs)) != len(pairs):
                raise ValueError
            return dict(pairs)

        # Avoid reflecting sensitive input in framework validation errors.
        try:
            data = json.loads(body.decode("utf-8"), object_pairs_hook=unique_fields)
            if not isinstance(data, dict) or not all(isinstance(v, str) and v.isprintable() and v for v in data.values()):
                raise ValueError
            target = "user_id" if disabling else "request_id"
            fields = {"organization", target, "decision"}
            if disabling:
                if data["decision"] != "disable":
                    raise ValueError
            elif data["decision"] == "approve":
                fields.add("subject")
                if len(data["subject"]) > 255:
                    raise ValueError
            elif data["decision"] != "reject":
                raise ValueError
            if (set(data) != fields or len(data["organization"]) > 36
                    or str(UUID(data[target])) != data[target]):
                raise ValueError
        except (ValueError, KeyError, RecursionError):
            raise HTTPException(400, "Invalid reviewer decision", headers=HEADERS) from None
        return proof, data

    async def decision_input(request: Request):
        return await reviewer_input(request, disabling=False)

    async def disable_input(request: Request):
        return await reviewer_input(request, disabling=True)

    @router.post("/reviewers/decision")
    def reviewer_decision(request: Request, inputs=Depends(decision_input)):
        return apply_review(request, inputs)

    @router.post("/reviewers/disable")
    def disable_reviewer(request: Request, inputs=Depends(disable_input)):
        return apply_review(request, inputs)

    def apply_review(request, inputs):
        proof, data = inputs
        auth = dict(token=request.cookies.get(SESSION, ""), proof=proof, organization_id=data["organization"])
        try:
            with session_factory() as db:
                if data["decision"] == "disable":
                    disable(db, **auth, user_id=data["user_id"])
                else:
                    approve = data["decision"] == "approve"
                    decide(db, **auth, request_id=data["request_id"], approve=approve,
                           verified_identity=(login.provider.issuer, data["subject"]) if approve else None)
        except HTTPException as exc:
            exc.headers = HEADERS
            raise
        except SQLAlchemyError:
            raise HTTPException(503, "Decision unavailable", headers=HEADERS) from None
        return Response(status_code=204, headers=HEADERS)

    @router.post("/logout")
    def logout(request: Request):
        proof = mutation_proof(request)
        with session_factory() as db:
            revoke_or_switch(db, token=request.cookies.get(SESSION, ""), proof=proof)
        response = Response(status_code=204, headers=HEADERS)
        for name in (SESSION, CSRF, FLOW):
            _cookie(response, name, "", 0)
        return response

    return router
