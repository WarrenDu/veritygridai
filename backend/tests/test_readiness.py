from contextlib import nullcontext
from os import getenv
from threading import Event
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from app import main
from app.readiness import Readiness


@pytest.fixture
def gateway(monkeypatch, gateway_database):
    # Exercise the release lifespan without seeding fixtures or using real identities.
    monkeypatch.setattr(main, "startup", lambda: None)
    monkeypatch.setattr(main, "engine", gateway_database)
    monkeypatch.setattr(main.settings, "redis_url", None)
    return gateway_database


def assert_unavailable(client):
    response = client.get("/ready")
    assert response.status_code == 503 and response.json() == {"status": "unavailable"}
    assert response.headers["cache-control"] == "no-store"
    live = client.get("/health")
    assert live.status_code == 200 and live.json() == {"status": "ok", "service": "veritygrid-backend"}


def test_unstarted_gateway_is_not_ready():
    assert_unavailable(TestClient(main.app))


def test_database_probe_is_read_only_and_recovers(gateway, caplog):
    queries = []

    @event.listens_for(gateway, "before_cursor_execute")
    def observe(conn, cursor, statement, params, context, many):
        queries.append(statement)
        if len(queries) == 2:
            raise OperationalError(statement, {}, RuntimeError("private-db-detail"))

    with TestClient(main.app) as client:
        response = client.get("/ready")
        assert response.status_code == 200 and response.json() == {"status": "ready"}
        assert response.headers["cache-control"] == "no-store"
        assert_unavailable(client)
        assert client.get("/ready").status_code == 200
    assert queries == ["SELECT 1"] * 3
    assert "private-db-detail" not in caplog.text


def test_configured_redis_is_required_and_recovers(gateway, monkeypatch, caplog):
    redis = Mock()
    redis.ping.side_effect = [True, RedisConnectionError("private-cache-detail"), False, True]
    monkeypatch.setattr(main.settings, "redis_url", "redis://cache.invalid")
    monkeypatch.setattr(main.Redis, "from_url", lambda *args, **kwargs: nullcontext(redis))
    with TestClient(main.app) as client:
        assert client.get("/ready").status_code == 200
        assert_unavailable(client)
        assert_unavailable(client)
        assert client.get("/ready").status_code == 200
    assert redis.ping.call_count == 4
    assert "private-cache-detail" not in caplog.text


def test_stalled_check_times_out_without_accumulating_workers(gateway, monkeypatch):
    release = Event()
    original = Readiness(gateway, None, timeout=0.1)
    check = Mock(side_effect=lambda: release.wait(4))
    monkeypatch.setattr(original, "_check", check)
    monkeypatch.setattr(main, "Readiness", lambda *_: original)
    with TestClient(main.app) as client:
        try:
            assert_unavailable(client)
            assert_unavailable(client)
            assert check.call_count == 1
        finally:
            release.set()


@pytest.mark.skipif(not getenv("VERITYGRID_TEST_REDIS_URL"), reason="Requires disposable Redis")
def test_real_database_and_redis(gateway, monkeypatch):
    monkeypatch.setattr(main.settings, "redis_url", getenv("VERITYGRID_TEST_REDIS_URL"))
    with TestClient(main.app) as client:
        assert client.get("/ready").status_code == 200


def test_release_gateway_keeps_browser_routes_private(gateway):
    with TestClient(main.app, follow_redirects=False) as client:
        for path in (
            "/auth/login", "/auth/callback", "/auth/session", "/auth/logout", "/sign-in",
            "/auth/reviewers/decision", "/auth/reviewers/disable",
        ):
            assert client.get(path).status_code == client.post(path).status_code == 404
