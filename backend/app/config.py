from os import environ
from pathlib import Path
import re
from urllib.parse import SplitResult, parse_qsl, urlsplit


def _production_url(value: str, schemes: tuple[str, ...]) -> SplitResult:
    # Drivers can use query options in preference to the validated authority.
    if not value.isprintable() or any(c.isspace() for c in value) or "#" in value or "\\" in value:
        raise ValueError
    url = urlsplit(value)
    if (url.scheme not in schemes or not url.hostname or url.port == 0 or url.netloc.endswith(":")
            or url.netloc.count("@") != 1 or not re.fullmatch(r"[0-9a-fA-F]{32,128}", url.password or "")):
        raise ValueError
    pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
    options = dict(pairs)
    if len(options) != len(pairs) or any(not v.strip() or not v.isprintable() for v in options.values()):
        raise ValueError
    if url.scheme == "postgresql+psycopg":
        if not url.username or not url.path.strip("/") or options.keys() - {
            "sslmode", "sslrootcert", "sslcert", "sslkey", "application_name", "connect_timeout",
        }:
            raise ValueError
        if "sslmode" in options and options["sslmode"] not in ("require", "verify-ca", "verify-full"):
            raise ValueError
        if "connect_timeout" in options and not re.fullmatch(r"[1-9][0-9]*", options["connect_timeout"]):
            raise ValueError
    else:
        if not re.fullmatch(r"/?[0-9]*", url.path) or (options and url.scheme != "rediss"):
            raise ValueError
        if options.keys() - {"ssl_ca_certs", "ssl_certfile", "ssl_keyfile", "ssl_cert_reqs"}:
            raise ValueError
        if options.get("ssl_cert_reqs", "required") != "required":
            raise ValueError
    return url


def validate_runtime(database_url: str, redis_url: str | None) -> None:
    mode = environ.get("VERITYGRID_MODE", "development")
    if mode not in ("development", "production"):
        raise ValueError("Unknown VERITYGRID_MODE")
    if mode == "development":
        return
    if any(environ.get(name) for name in (
        "VERITYGRID_DEMO_REVIEWER_TOKEN", "VERITYGRID_DEMO_ADMIN_TOKEN",
        "VERITYGRID_SANDBOX_TOKEN", "VERITYGRID_SANDBOX_LEDGER_ID",
        "VERITYGRID_STRIPE_TEST_KEY", "VERITYGRID_STRIPE_TEST_WEBHOOK_SECRET",
    )):
        raise ValueError("Demo credentials are forbidden in production")
    try:
        db = _production_url(database_url, ("postgresql+psycopg",))
        cache = _production_url(redis_url or "", ("redis", "rediss"))
        if db.password == cache.password:
            raise ValueError
    except ValueError:
        raise ValueError("Invalid production PostgreSQL or Redis configuration. "
                         "Use distinct random hex passwords and supported connection options.") from None


class Settings:
    def __init__(self) -> None:
        root = Path(__file__).resolve().parents[1]
        self.database_url = environ.get(
            "VERITYGRID_DATABASE_URL", f"sqlite:///{(root / 'veritygrid.db').as_posix()}"
        )
        self.redis_url = environ.get("VERITYGRID_REDIS_URL") or None
        validate_runtime(self.database_url, self.redis_url)
        self.rate_limit_requests = positive_int("VERITYGRID_RATE_LIMIT_REQUESTS", 60)
        self.rate_limit_window_seconds = positive_int("VERITYGRID_RATE_LIMIT_WINDOW_SECONDS", 60)


def positive_int(name: str, default: int) -> int:
    try:
        value = int(environ.get(name, str(default)))
    except ValueError:
        raise ValueError(f"{name} must be a positive 32-bit integer") from None
    if not 1 <= value <= 2_147_483_647:
        raise ValueError(f"{name} must be a positive 32-bit integer")
    return value


settings = Settings()
