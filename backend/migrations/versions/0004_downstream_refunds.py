"""Add unresolved downstream refund reservations."""

import sqlalchemy as sa
from alembic import op


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "downstream_refunds",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("organization_id", sa.String(36), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("agent_id", sa.String(36), nullable=False),
        sa.Column("adapter_id", sa.String(100), nullable=False),
        sa.Column("order_id", sa.String(18), nullable=False),
        sa.Column("amount", sa.String(12), nullable=False),
        sa.Column("decision_id", sa.String(36), nullable=False),
        sa.Column("reserved_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ("organization_id", "idempotency_key"),
            ("execution_intents.organization_id", "execution_intents.idempotency_key"),
        ),
        sa.UniqueConstraint("organization_id", "idempotency_key", name="uq_downstream_refund_intent"),
    )
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 3")


def downgrade() -> None:
    op.drop_table("downstream_refunds")
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 2")
