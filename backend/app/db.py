from contextlib import contextmanager

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


def create_database_engine(database_url: str):
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite":
        engine = create_engine(url, hide_parameters=True, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys = ON")

        return engine
    if url.get_backend_name() == "postgresql":
        return create_engine(url, hide_parameters=True, isolation_level="READ COMMITTED",
                             connect_args={"options": "-c timezone=UTC"})
    raise ValueError("VerityGrid supports SQLite and PostgreSQL database URLs")


engine = create_database_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def lock_writes(db):
    if db.get_bind().dialect.name == "postgresql":
        # Serialize policy, approval, spending, and audit updates until commit.
        db.execute(text("SELECT pg_advisory_xact_lock(1447511881, 1)"))
    else:
        db.execute(text("BEGIN IMMEDIATE"))


@contextmanager
def write_transaction(db):
    with db.begin():
        lock_writes(db)
        yield


def get_write_db():
    with SessionLocal() as db:
        with write_transaction(db):
            yield db


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
