"""Add durable execution intents."""

import sqlalchemy as sa
from alembic import op


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "execution_intents",
        sa.Column("organization_id", sa.String(36), primary_key=True),
        sa.Column("idempotency_key", sa.String(200), primary_key=True),
        sa.Column("agent_id", sa.String(36), nullable=False),
        sa.Column("action_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("execution_id", sa.String(36), sa.ForeignKey("execution_records.id"), nullable=True),
    )
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 2")


def downgrade() -> None:
    op.drop_table("execution_intents")
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 1")
