import json
from unittest.mock import patch

import httpx
from joserfc.jwk import RSAKey
import pytest

from app import oidc_preflight as preflight


@pytest.fixture(scope="module")
def pins():
    return [RSAKey.generate_key(2048, parameters={"kid": kid}).as_dict(private=False)
            for kid in ("one", "two")]


@pytest.fixture
def config(pins):
    return dict(issuer="https://id.example/realm", origin="https://console.example",
                client_id="dashboard", authorization_endpoint="https://id.example/authorize",
                token_endpoint="https://id.example/token", jwks_uri="https://id.example/keys",
                signing_keys=pins, trusted_proxy_ips=["192.0.2.5"], requests_per_window=20, window_seconds=60)


def metadata(config):
    return {**{name: config[name] for name in ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri")},
            "id_token_signing_alg_values_supported": ["RS256"], "response_types_supported": ["code"],
            "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["client_secret_basic"]}


def test_offline_by_default_no_secrets_in_diagnostics(config, tmp_path, capsys):
    path = tmp_path / "review.json"
    path.write_text(json.dumps(config))
    with patch.object(httpx.Client, "send", side_effect=AssertionError("unexpected network")):
        preflight.main([str(path)])
    assert "Provider was not contacted" in capsys.readouterr().out
    path.write_text(json.dumps({**config, "client_secret": "must-stay-private"}))
    with pytest.raises(SystemExit) as error:
        preflight.main([str(path), "--check-provider"])
    assert "must-stay-private" not in str(error.value) + str(capsys.readouterr())


@pytest.mark.parametrize("change", [
    {"trusted_proxy_ips": ["*"]}, {"trusted_proxy_ips": ["10.0.0.0/8"]},
    {"trusted_proxy_ips": ["127.0.0.1,192.0.2.1"]}, {"requests_per_window": True},
    {"requests_per_window": 0}, {"window_seconds": -1}, {"window_seconds": "60"},
    {"authorization_endpoint": "https://console.example:8443/authorize"},
    {"origin": "https://127.0.0.1", "authorization_endpoint": "https://127.1/authorize"},
    {"origin": "https://console.example/path"}, {"jwks_uri": "http://id.example/keys"},
    {"issuer": "https://user:password@id.example"}, {"signing_keys": []},
    {"authorization_endpoint": "https://id.example/../authorize"}, {"client_secret": "no"},
])
def test_invalid_deployment(config, change):
    with pytest.raises(ValueError):
        preflight.Deployment.model_validate({**config, **change})


def test_reject_duplicate_fields_and_private_or_ambiguous_keys(config, pins, tmp_path):
    path = tmp_path / "review.json"
    path.write_text('{"window_seconds":1,' + json.dumps(config)[1:])
    with pytest.raises(ValueError):
        preflight.load_settings(path)
    for keys in ([pins[0], pins[0]], [{**pins[0], "d": "private"}], [{**pins[0], "kid": ""}]):
        with pytest.raises(ValueError):
            preflight.Deployment.model_validate({**config, "signing_keys": keys})


@pytest.mark.parametrize("change", [
    {"jwks_uri": "https://other.example/keys"}, {"issuer": "https://other.example"},
    {"authorization_endpoint": "https://other.example/auth"}, {"token_endpoint": "https://other.example/token"},
    {"grant_types_supported": ["password"]}, {"scopes_supported": ["profile"]},
    {"response_types_supported": ["token"]}, {"code_challenge_methods_supported": ["plain"]},
    {"token_endpoint_auth_methods_supported": ["none"]}, {"id_token_signing_alg_values_supported": "RS256"},
])
def test_metadata_drift_stops_before_key_fetch(config, change):
    def handler(request):
        assert str(request.url) == config["issuer"] + "/.well-known/openid-configuration"
        return httpx.Response(200, json={**metadata(config), **change})

    with pytest.raises(ValueError):
        preflight.check_provider(preflight.Deployment(**config), transport=httpx.MockTransport(handler))


def test_exact_pins_requires_explicit_provider_check(tmp_path, capsys):
    with patch.object(httpx.Client, "send") as send:
        with pytest.raises(SystemExit) as error:
            preflight.main([str(tmp_path / "review.json"), "--require-exact-pins", "--check-dashboard"])
        assert error.value.code == 2
        assert "--require-exact-pins requires --check-provider" in capsys.readouterr().err
        send.assert_not_called()


def test_exact_pins_after_rotation(config, pins, tmp_path, capsys):
    path = tmp_path / "review.json"
    path.write_text(json.dumps(config))
    args = [str(path), "--check-provider"]
    strict = [*args, "--require-exact-pins"]

    def respond(request, **kwargs):
        if str(request.url) == config["jwks_uri"]:
            return httpx.Response(200, json={"keys": advertised})
        return httpx.Response(200, json=metadata(config))

    with patch.object(httpx.Client, "send", side_effect=respond):
        advertised = pins[1:]
        preflight.main(args)
        assert "Unadvertised pins = 1" in capsys.readouterr().out
        with pytest.raises(SystemExit, match="Unadvertised pins = 1"):
            preflight.main(strict)
        assert not capsys.readouterr().out

        path.write_text(json.dumps({**config, "signing_keys": pins[1:]}))
        preflight.main(strict)
        assert "Unadvertised pins = 0" in capsys.readouterr().out
        advertised = pins[:1]
        with pytest.raises(SystemExit, match="Unapproved provider signing key"):
            preflight.main(strict)


def test_discovery_only_uses_pinned_urls_and_never_expands_trust(config, pins):
    def handler(request):
        assert request.method == "GET"
        assert "authorization" not in request.headers and "cookie" not in request.headers
        if str(request.url) == config["issuer"] + "/.well-known/openid-configuration":
            return httpx.Response(200, json=metadata(config), headers={"set-cookie": "sid=provider; Path=/"})
        assert str(request.url) == config["jwks_uri"]
        return httpx.Response(200, json={"keys": advertised})

    transport = httpx.MockTransport(handler)
    overlap = preflight.Deployment(**config)
    for advertised in (pins, pins[:1], pins[1:]):
        assert preflight.check_provider(overlap, transport=transport) == len(advertised)
    for advertised in ([], [{**pins[1], "kid": pins[0]["kid"]}], [{**pins[0], "kid": "untrusted"}]):
        with pytest.raises(ValueError):
            preflight.check_provider(overlap, transport=transport)
    advertised = pins[:1]
    retired = preflight.Deployment(**{**config, "signing_keys": pins[1:]})
    with pytest.raises(ValueError):
        preflight.check_provider(retired, transport=transport)


@pytest.mark.parametrize("response", [
    httpx.Response(302, headers={"location": "https://other.example/"}),
    httpx.Response(200, content=b"x" * (preflight.MAX_BYTES + 1)),
    httpx.Response(200, content=b'{"issuer":"a","issuer":"b"}'),
])
def test_no_redirects_oversized_or_ambiguous_provider_documents(config, response):
    calls = []

    def handler(request):
        calls.append(request.url)
        return response

    with pytest.raises(ValueError):
        preflight.check_provider(preflight.Deployment(**config), transport=httpx.MockTransport(handler))
    assert len(calls) == 1


def test_failure_reports_safe_reason_only(config, tmp_path, capsys):
    path = tmp_path / "review.json"
    path.write_text(json.dumps(config))
    with patch.object(preflight, "check_provider", side_effect=httpx.ReadError("private-error")):
        with pytest.raises(SystemExit) as error:
            preflight.main([str(path), "--check-provider"])
    assert "private-error" not in str(error.value) + str(capsys.readouterr())
    with patch.object(preflight, "check_provider", side_effect=preflight.ProviderMismatch("Discovery mismatch.")):
        with pytest.raises(SystemExit, match="Discovery mismatch"):
            preflight.main([str(path), "--check-provider"])


def dashboard_response(path, **changes):
    page = path == "/sign-in"
    headers = {
        "Content-Type": "text/html; charset=utf-8" if page else "application/json",
        "Cache-Control": "private, no-store", "Referrer-Policy": "same-origin" if page else "no-referrer",
        "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'none'; object-src 'none'",
        "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
    }
    headers.update(changes.get("headers", {}))
    body = b"<html>Sign in</html>" if page else b'{"authenticated":false}'
    return httpx.Response(changes.get("status", 200), headers=headers, content=changes.get("body", body))


def test_dashboard_only_contacts_anonymous_routes(config):
    calls = []

    def handler(request):
        assert request.method == "GET" and not request.url.query
        assert "cookie" not in request.headers and "authorization" not in request.headers
        calls.append(str(request.url))
        return dashboard_response(request.url.path)

    preflight.check_dashboard(preflight.Deployment(**config), transport=httpx.MockTransport(handler))
    assert calls == [config["origin"] + path for path in ("/sign-in", "/auth/session")]


@pytest.mark.parametrize("path,changes", [
    ("/sign-in", {"status": 302, "headers": {"Location": "https://other.example/"}}),
    ("/sign-in", {"headers": {"Set-Cookie": "sid=private; Path=/"}}),
    ("/sign-in", {"headers": {"Referrer-Policy": "no-referrer"}}),
    ("/sign-in", {"headers": {"Content-Security-Policy": "frame-ancestors *; frame-ancestors 'none'"}}),
    ("/sign-in", {"headers": {"X-Frame-Options": "SAMEORIGIN"}}),
    ("/sign-in", {"body": b""}),
    ("/sign-in", {"body": b"x" * (preflight.MAX_BYTES + 1)}),
    ("/auth/session", {"headers": {"Cache-Control": "public"}}),
    ("/auth/session", {"headers": {"Content-Type": "text/html"}}),
    ("/auth/session", {"headers": {"Referrer-Policy": "same-origin"}}),
    ("/auth/session", {"body": b'{"authenticated":true}'}),
    ("/auth/session", {"body": b'{"authenticated":0}'}),
    ("/auth/session", {"body": b'{"authenticated":true,"authenticated":false}'}),
    ("/auth/session", {"body": b'{"authenticated":false,"organization":"private"}'}),
])
def test_dashboard_rejects_unexpected_responses(config, path, changes):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return dashboard_response(request.url.path, **(changes if request.url.path == path else {}))

    with pytest.raises(ValueError):
        preflight.check_dashboard(preflight.Deployment(**config), transport=httpx.MockTransport(handler))
    assert calls == (["/sign-in"] if path == "/sign-in" else ["/sign-in", "/auth/session"])


def test_dashboard_cli_suppresses_response_details(config, tmp_path, capsys):
    path = tmp_path / "review.json"
    path.write_text(json.dumps(config))
    with patch.object(preflight, "check_dashboard", side_effect=httpx.ReadError("private-error")):
        with pytest.raises(SystemExit, match="Dashboard check failed") as error:
            preflight.main([str(path), "--check-dashboard"])
    assert "private-error" not in str(error.value) + str(capsys.readouterr())
