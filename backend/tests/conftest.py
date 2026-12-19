from os import getenv
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker
from app.models import Organization
from sqlalchemy.schema import CreateSchema, DropSchema

from app import db


@pytest.fixture
def gateway_database(tmp_path):
    url = getenv("VERITYGRID_TEST_POSTGRES_URL")
    if not url:
        engine = db.create_database_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
        try:
            yield engine
        finally:
            engine.dispose()
        return

    schema = f"vg_test_{uuid4().hex}"
    admin_engine = db.create_database_engine(url)
    engine = db.create_database_engine(url)
    with admin_engine.begin() as connection:
        connection.execute(CreateSchema(schema))

    @event.listens_for(engine, "connect")
    def set_search_path(driver_connection, _):
        with driver_connection.cursor() as cursor:
            cursor.execute(f'SET search_path TO "{schema}"')
        driver_connection.commit()

    try:
        config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            command.check(config)
        yield engine
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin_engine.dispose()


def migrate(engine, target):
    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, target)
        if target == "head":
            command.check(config)


@pytest.fixture
def identity_store(gateway_database):
    migrate(gateway_database, "head")
    factory = sessionmaker(bind=gateway_database, expire_on_commit=False)
    with factory.begin() as db:
        db.add_all(Organization(id=name, name=name) for name in ("a", "b"))
    return factory
