import pytest

from app.config import validate_runtime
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
