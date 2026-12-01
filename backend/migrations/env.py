from alembic import context

from app import models
from app.db import engine


def run_migrations(**options):
    context.configure(target_metadata=models.Base.metadata, **options)
    with context.begin_transaction():
        context.run_migrations()


connection = context.config.attributes.get("connection")
if context.is_offline_mode():
    run_migrations(dialect_name=engine.dialect.name, literal_binds=True)
elif connection is not None:
    run_migrations(connection=connection)
else:
    with engine.connect() as connection:
        run_migrations(connection=connection)
