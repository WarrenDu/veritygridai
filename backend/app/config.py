from os import environ
from pathlib import Path


class Settings:
    def __init__(self) -> None:
        root = Path(__file__).resolve().parents[1]
        self.database_url = environ.get(
            "VERITYGRID_DATABASE_URL", f"sqlite:///{(root / 'veritygrid.db').as_posix()}"
        )


settings = Settings()
