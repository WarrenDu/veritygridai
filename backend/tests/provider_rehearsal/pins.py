"""Build rehearsal-only pins from the two direct, TLS-verified container responses."""
import json
from pathlib import Path
import sys

folder = Path(sys.argv[1])
issuer = "https://localhost:18443/realms/rehearsal"
protocol = issuer + "/protocol/openid-connect"
keys = []
for port in (18446, 18447):
    document = json.loads((folder / f"{port}.json").read_text())
    key, = [k for k in document["keys"] if k.get("use") == "sig" and k.get("alg") == "RS256"]
    keys.append({name: key[name] for name in ("kid", "kty", "n", "e", "use", "alg")})
if keys[0]["kid"] == keys[1]["kid"] or keys[0]["n"] == keys[1]["n"]:
    raise RuntimeError("Two independent signing keys are required")
for name, pins in (("overlap", keys), ("retired", keys[1:])):
    settings = {
        "issuer": issuer, "origin": "https://127.0.0.1:18444", "client_id": "dashboard",
        "authorization_endpoint": protocol + "/auth", "token_endpoint": protocol + "/token",
        "jwks_uri": protocol + "/certs", "signing_keys": pins, "trusted_proxy_ips": ["127.0.0.1"],
        "requests_per_window": 15, "window_seconds": 60,
    }
    (folder / f"{name}.json").write_text(json.dumps(settings))
