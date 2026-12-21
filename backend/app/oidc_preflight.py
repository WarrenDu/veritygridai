"""Read-only OIDC deployment checks. No credentials or browser routes required."""
import argparse
import json
from pathlib import Path
import ssl
from urllib.parse import urlsplit

import httpx
from joserfc.jwk import KeySet
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .oidc import Provider, pin_keys, validate_browser_hosts, validate_endpoint
from .server import server_options

MAX_BYTES = 262144


class ProviderMismatch(ValueError):
    """Only fixed diagnostic text may be shown to an operator."""


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _document(data):
    if len(data) > MAX_BYTES:
        raise ValueError("Oversized document")
    obj = json.loads(data, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError("Expected an object")
    return obj


def _keys(records):
    if not isinstance(records, list) or not records:
        raise ValueError("Expected a list of public keys")
    for key in records:
        if (not isinstance(key, dict) or key.get("kty") != "RSA" or not key.get("kid")
                or set(key) - {"kid", "kty", "n", "e", "alg", "use", "key_ops", "x5c", "x5t", "x5t#S256"}
                or not all(isinstance(key.get(k), str) and key[k] for k in ("kid", "n", "e"))):
            raise ValueError("Expected public RSA signing keys with identifiers")
    return pin_keys(KeySet.import_key_set({"keys": records}))


class Deployment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    issuer: str
    client_id: str
    origin: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    signing_keys: list[dict]
    trusted_proxy_ips: list[str]
    requests_per_window: int = Field(ge=1, le=2147483647)
    window_seconds: int = Field(ge=1, le=2147483647)

    @model_validator(mode="after")
    def validate_settings(self):
        for value in (self.issuer, self.origin, self.authorization_endpoint, self.token_endpoint, self.jwks_uri):
            validate_endpoint(value)
            if str(httpx.URL(value)) != value:
                raise ValueError("Noncanonical endpoint")
        if self.origin != "https://" + urlsplit(self.origin).netloc:
            raise ValueError("Expected a dashboard origin")
        validate_browser_hosts(self.origin, self.authorization_endpoint)
        if not self.client_id.strip() or not self.client_id.isprintable():
            raise ValueError("Missing client ID")
        if any(not ip or "," in ip for ip in self.trusted_proxy_ips):
            raise ValueError("Expected individual proxy addresses")
        server_options(",".join(self.trusted_proxy_ips))
        _keys(self.signing_keys)
        return self

    def provider(self, secret: str) -> Provider:
        return Provider(self.issuer, self.client_id, secret, self.authorization_endpoint,
                        self.token_endpoint, self.origin, _keys(self.signing_keys))


def load_settings(path: Path) -> Deployment:
    with path.open("rb") as stream:
        return Deployment.model_validate(_document(stream.read(MAX_BYTES + 1)))


def _get(client, url):
    # Only request operator-configured URLs. Never follow redirects or metadata links.
    with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
        if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
            raise ValueError("Unexpected provider response")
        data = bytearray()
        for block in response.iter_bytes():
            if len(data) + len(block) > MAX_BYTES:
                raise ValueError("Oversized provider response")
            data.extend(block)
        return _document(data)


def check_provider(settings: Deployment, *, context=None, transport=None) -> int:
    with httpx.Client(verify=context if context is not None else True, transport=transport,
                      trust_env=False, follow_redirects=False, timeout=5) as client:
        metadata = _get(client, settings.issuer.rstrip("/") + "/.well-known/openid-configuration")
        for field in ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"):
            if metadata.get(field) != getattr(settings, field):
                raise ProviderMismatch(f"Discovery mismatch for {field}.")
        for field, required in (
            ("response_types_supported", "code"), ("code_challenge_methods_supported", "S256"),
            ("id_token_signing_alg_values_supported", "RS256"),
            ("token_endpoint_auth_methods_supported", "client_secret_basic"),
        ):
            values = metadata.get(field)
            if not isinstance(values, list) or required not in values:
                raise ProviderMismatch(f"Missing provider capability in {field}.")
        for field, required in (("grant_types_supported", "authorization_code"), ("scopes_supported", "openid")):
            if field in metadata and (not isinstance(metadata[field], list) or required not in metadata[field]):
                raise ProviderMismatch(f"Missing provider capability in {field}.")
        client.cookies.clear()
        jwks = _get(client, settings.jwks_uri)

    keys = jwks.get("keys")
    if not isinstance(keys, list) or not all(isinstance(key, dict) for key in keys):
        raise ValueError("Invalid provider key set")
    advertised = _keys([
        key for key in keys if key.get("kty") == "RSA" and key.get("use", "sig") == "sig"
        and key.get("alg", "RS256") == "RS256"
    ])
    approved = {key.kid: key.thumbprint() for key in _keys(settings.signing_keys)}
    for key in advertised:
        if approved.get(key.kid) != key.thumbprint():
            raise ProviderMismatch("Unapproved provider signing key.")
    return len(advertised.keys)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("config", type=Path)
    parser.add_argument("--check-provider", action="store_true", help="Fetch discovery and public keys over HTTPS")
    parser.add_argument("--ca-file", type=Path, help="Trusted CA bundle for a private provider")
    args = parser.parse_args(argv)
    if args.ca_file and not args.check_provider:
        parser.error("--ca-file requires --check-provider")
    try:
        settings = load_settings(args.config)
    except Exception:
        raise SystemExit("Invalid OIDC configuration. Check format, endpoints, keys, proxies and quotas.") from None
    if args.check_provider:
        try:
            count = check_provider(settings, context=ssl.create_default_context(cafile=args.ca_file))
        except ProviderMismatch as exc:
            raise SystemExit(f"OIDC provider check failed. {exc}") from None
        except Exception:
            raise SystemExit("OIDC provider check failed. Verify TLS, metadata, capabilities and key pins.") from None
        print(f"Provider metadata verified. Advertised RS256 keys verified = {count}. "
              f"Unadvertised pins = {len(settings.signing_keys) - count}.")
    else:
        print("Offline configuration valid. Provider was not contacted.")
    print("Browser login remains disabled. Deployment review is still required.")


if __name__ == "__main__":
    main()
