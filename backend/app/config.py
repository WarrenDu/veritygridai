from os import environ
from pathlib import Path


class Settings:
    def __init__(self) -> None:
        root = Path(__file__).resolve().parents[1]
        self.database_url = environ.get(
            "VERITYGRID_DATABASE_URL", f"sqlite:///{(root / 'veritygrid.db').as_posix()}"
        )
        self.redis_url = environ.get("VERITYGRID_REDIS_URL") or None
        self.rate_limit_requests = positive_int("VERITYGRID_RATE_LIMIT_REQUESTS", 60)
        self.rate_limit_window_seconds = positive_int("VERITYGRID_RATE_LIMIT_WINDOW_SECONDS", 60)


def positive_int(name: str, default: int) -> int:
    value = int(environ.get(name, str(default)))
    if not 1 <= value <= 2_147_483_647:
        raise ValueError(f"{name} must be a positive 32-bit integer")
    return value


settings = Settings()
