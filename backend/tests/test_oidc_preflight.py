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
