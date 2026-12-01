from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


engine = create_engine(settings.database_url, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_write_db():
    with SessionLocal() as db:
        with db.begin():
            db.execute(text("BEGIN IMMEDIATE"))
            yield db


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
