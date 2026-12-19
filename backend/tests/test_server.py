from logging import LogRecord

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import pytest
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.server import StripQuery, server_options


@pytest.mark.parametrize("value", ["*", "0.0.0.0", "::", "10.0.0.0/8", "example.com", "127.0.0.1,"])
def test_broad_or_ambiguous_proxy_trust_is_rejected(value):
    with pytest.raises(ValueError):
        server_options(value)


@pytest.mark.parametrize("trusted,expected", [
    ("", "192.0.2.1"), ("192.0.2.2", "192.0.2.1"), ("192.0.2.1,::1", "198.51.100.2"),
])
def test_only_explicit_proxy_can_set_peer_and_scheme(trusted, expected, monkeypatch):
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    options = server_options(trusted)
    app = FastAPI()

    @app.get("/")
    def peer(request: Request):
        return [request.client.host, request.url.scheme]

    if options["proxy_headers"]:
        app = ProxyHeadersMiddleware(app, trusted_hosts=options["forwarded_allow_ips"])
    with TestClient(app, client=("192.0.2.1", 1234)) as client:
        response = client.get("/", headers={"x-forwarded-for": "198.51.100.2", "x-forwarded-proto": "https"})
        assert response.json() == [expected, "http" if expected == "192.0.2.1" else "https"]


def test_access_filter_drops_query_and_unrecognized_records():
    record = LogRecord("uvicorn.access", 20, "", 1, '%s - "%s %s HTTP/%s" %d',
                       ("peer", "GET", "/auth/callback?code=secret&state=private", "1.1", 400), None)
    scrub = StripQuery()
    assert scrub.filter(record)
    assert record.getMessage() == 'peer - "GET /auth/callback HTTP/1.1" 400'
    record.args = ("unexpected",)
    assert not scrub.filter(record)
