"""Review-only browser adapter. Never mounted by app.main."""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from redis.exceptions import RedisError
from sqlalchemy import func, select

from .models import Agent, ApprovalRequest, utcnow
from .oidc import LOGIN_TTL, LoginFlow
from .sessions import ABSOLUTE, MutationProof, revoke_or_switch, session_scope

FLOW = "__Host-vg-flow"
SESSION = "__Host-vg-session"
CSRF = "__Host-vg-csrf"
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _cookie(response, name, value, seconds):
    response.set_cookie(name, value, max_age=seconds, secure=True, httponly=name != CSRF,
                        samesite="lax", path="/")


def browser_router(login: LoginFlow, session_factory) -> APIRouter:
    router = APIRouter(prefix="/auth")
    origin = login.provider.origin

    def check_request(request):
        if "authorization" in request.headers:
            raise HTTPException(400, "Conflicting authentication")
        if request.method == "POST" and request.headers.getlist("origin") != [origin]:
            raise HTTPException(403, "Invalid origin")

    @router.get("/session")
    def status(request: Request):
        check_request(request)
        token = request.cookies.get(SESSION)
        if token is None:
            return JSONResponse({"authenticated": False}, headers=HEADERS)
        try:
            with session_factory() as db, session_scope(db, token) as (org, role):
                result = {"authenticated": True, "organization": org, "role": role}
                result["pending"] = db.scalar(select(func.count()).select_from(ApprovalRequest).where(
                    ApprovalRequest.organization_id == org, ApprovalRequest.status == "PENDING",
                    ApprovalRequest.expires_at > utcnow(),
                ))
                if role == "ADMIN":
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
        if SESSION in request.cookies:
            raise HTTPException(409, "Sign out first")
        try:
            url, binding = login.start(organization, role)
        except RedisError:
            raise HTTPException(503, "Login unavailable") from None
        response = RedirectResponse(url, status_code=303, headers=HEADERS)
        _cookie(response, FLOW, binding, LOGIN_TTL)
        return response

    @router.get("/callback")
    def callback(request: Request):
        check_request(request)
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

    @router.post("/logout")
    def logout(request: Request):
        check_request(request)
        with session_factory() as db:
            revoke_or_switch(db, token=request.cookies.get(SESSION, ""),
                             proof=MutationProof(request.headers.get("x-csrf-token", ""),
                                                 request.headers["origin"], origin))
        response = Response(status_code=204, headers=HEADERS)
        for name in (SESSION, CSRF, FLOW):
            _cookie(response, name, "", 0)
        return response

    return router
