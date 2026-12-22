"""Disposable, in-process gateway for the standalone example scripts."""

import os
import sys
from contextlib import contextmanager
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from veritygrid import VerityGrid


@contextmanager
def local_gateway(*, order_status_demo=False):
    # Configure the backend before its first import. Never inherit a database,
    # downstream adapter, operator identity or Redis service from the caller.
    if "app.config" in sys.modules or "app.db" in sys.modules:
        raise RuntimeError("Run each local example in a fresh Python process.")
    with TemporaryDirectory() as directory, patch.dict(os.environ):
        for name in list(os.environ):
            if name.startswith("VERITYGRID_"):
                del os.environ[name]
        admin, reviewer = token_urlsafe(32), token_urlsafe(32)
        os.environ.update(
            VERITYGRID_DATABASE_URL="sqlite:///" + (Path(directory) / "demo.db").as_posix(),
            VERITYGRID_DEMO_ADMIN_TOKEN=admin,
            VERITYGRID_DEMO_REVIEWER_TOKEN=reviewer,
        )
        from app.main import app, engine

        try:
            with TestClient(app) as api:
                if order_status_demo:
                    # Seed only this disposable database. Never grant the read to existing deployments.
                    from app.db import SessionLocal
                    from app.environment import SyntheticOrderStatus
                    from app.models import Policy, RegisteredTool

                    app.state.synthetic_order_status = SyntheticOrderStatus()
                    with SessionLocal.begin() as session:
                        session.add(RegisteredTool(organization_id="demo-org", name="get_order_status", version="1"))
                        policy = session.query(Policy).filter_by(
                            organization_id="demo-org", agent_id="agent-permitted",
                        ).one()
                        policy.rules = {**policy.rules, "allow_tools": ["get_order_status"],
                                        "allow_orders": ["ORDER-1024"]}
                        policy.version = "demo-order-status-v1"
                yield api, admin, reviewer
        finally:
            engine.dispose()


def demo_agent(api: TestClient, role: str) -> VerityGrid:
    # Route SDK requests into the real FastAPI handlers without opening a port.
    def send(request: httpx.Request) -> httpx.Response:
        response = api.request(request.method, str(request.url), headers=dict(request.headers), content=request.content)
        return httpx.Response(response.status_code, content=response.content)

    return VerityGrid(
        f"demo-{role}-key-123456", organization_id="demo-org", agent_id=f"agent-{role}",
        session_id="example-session", base_url="http://testserver", transport=httpx.MockTransport(send),
    )
