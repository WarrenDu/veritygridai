from os import environ
from pathlib import Path
import re
from urllib.parse import urlsplit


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
    db, cache = urlsplit(database_url), urlsplit(redis_url or "")
    if (db.scheme != "postgresql+psycopg" or cache.scheme not in ("redis", "rediss")
            or not db.hostname or not cache.hostname or db.password == cache.password
            or not all(re.fullmatch(r"[0-9a-fA-F]{32,128}", u.password or "") for u in (db, cache))):
        raise ValueError("Production requires PostgreSQL and Redis with distinct random hex passwords")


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
    value = int(environ.get(name, str(default)))
    if not 1 <= value <= 2_147_483_647:
        raise ValueError(f"{name} must be a positive 32-bit integer")
    return value


settings = Settings()
