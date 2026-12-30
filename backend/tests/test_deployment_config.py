import os
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.config import positive_int, validate_runtime
from app.operators import deployment_operators


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setenv("VERITYGRID_MODE", "production")
    for name in ("DEMO_ADMIN_TOKEN", "DEMO_REVIEWER_TOKEN", "SANDBOX_TOKEN", "SANDBOX_LEDGER_ID",
                 "STRIPE_TEST_KEY", "STRIPE_TEST_WEBHOOK_SECRET", "OPERATOR_IDENTITIES"):
        monkeypatch.delenv("VERITYGRID_" + name, raising=False)
    return "postgresql+psycopg://app:" + "a" * 64 + "@postgres/db", "redis://:" + "b" * 64 + "@redis/0"


def test_production_rejects_demo_settings(production, monkeypatch):
    validate_runtime(*production)
    for name in ("DEMO_ADMIN_TOKEN", "DEMO_REVIEWER_TOKEN", "SANDBOX_TOKEN", "STRIPE_TEST_KEY"):
        with monkeypatch.context() as env:
            env.setenv("VERITYGRID_" + name, "test")
            with pytest.raises(ValueError, match="Demo credentials"):
                validate_runtime(*production)


def test_production_requires_isolated_services(production):
    db, cache = production
    for args in [("sqlite:///test.db", cache), (db, None), (db, "redis://redis"),
                 (db, cache.replace("b" * 64, "a" * 64))]:
        with pytest.raises(ValueError):
            validate_runtime(*args)


@pytest.mark.parametrize("raw", ["", "[]", "invalid"])
def test_production_never_falls_back_to_demo(production, monkeypatch, raw):
    monkeypatch.setenv("VERITYGRID_OPERATOR_IDENTITIES", raw)
    with pytest.raises(ValueError):
        deployment_operators()


@pytest.mark.parametrize("index,suffix", [
    (0, "?password=private-marker"), (0, "?host=other"), (0, "?options=private-marker"),
    (0, "?sslmode=disable"), (0, "?sslmode=require&sslmode=verify-full"), (0, "?connect_timeout=0"),
    (0, "?application_name=private-marker%0A"),
    (1, "?%70assword=private-marker"), (1, "?socket_timeout=0"), (1, "?db=10"),
    (1, "?ssl_cert_reqs=none"), (1, "#private-marker"), (1, "\n"),
])
def test_production_rejects_connection_overrides(production, index, suffix):
    urls = list(production)
    urls[index] += suffix
    with pytest.raises(ValueError) as error:
        validate_runtime(*urls)
    assert "private-marker" not in str(error.value)


def test_production_preserves_tls_configuration(production):
    db, redis = production
    validate_runtime(db + "?sslmode=verify-full&sslrootcert=/certs/ca.crt",
                     redis.replace("redis:", "rediss:") + "?ssl_ca_certs=/certs/ca.crt")


def test_config_errors_do_not_echo_values(production, monkeypatch):
    db, redis = production
    with pytest.raises(ValueError) as error:
        validate_runtime(db.replace("@postgres/", "@postgres:private-marker/"), redis)
    assert "private-marker" not in str(error.value)
    monkeypatch.setenv("VERITYGRID_RATE_LIMIT_REQUESTS", "private-marker")
    with pytest.raises(ValueError) as error:
        positive_int("VERITYGRID_RATE_LIMIT_REQUESTS", 60)
    assert "private-marker" not in str(error.value)


def test_sql_errors_hide_bound_parameters(gateway_database):
    with gateway_database.connect() as connection, pytest.raises(SQLAlchemyError) as error:
        connection.execute(text("SELECT :value FROM missing_config_test_table"), {"value": "private-marker"})
    assert "private-marker" not in str(error.value)


def test_production_gateway_excludes_developer_surfaces(production):
    # Import with production settings in a fresh process. No lifespan or network access.
    db, redis = production
    script = """
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app, follow_redirects=False)
for path in ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json", "/playground"):
    assert client.get(path).status_code == 404, path
headers = {"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"}
assert client.get("/health", headers=headers).status_code == 200
for response in (client.options("/health", headers=headers), client.get("/health", headers=headers)):
    assert "access-control-allow-origin" not in response.headers
assert client.get("/ready").status_code == 503
"""
    subprocess.run([sys.executable, "-c", script], check=True, timeout=30,
                   cwd=Path(__file__).resolve().parents[1],
                   env=dict(os.environ, VERITYGRID_DATABASE_URL=db, VERITYGRID_REDIS_URL=redis))
