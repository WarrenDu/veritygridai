"""Store authenticated Stripe test refund notifications for later verification."""

import sqlalchemy as sa
from alembic import op


revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "stripe_test_events",
        sa.Column("event_id", sa.String(100), primary_key=True),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("charge_id", sa.String(100), nullable=False),
        sa.Column("receipt_id", sa.String(100), nullable=False),
        sa.Column("operation_id", sa.String(36), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(32), nullable=True),
    )
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 4")


def downgrade() -> None:
    op.drop_table("stripe_test_events")
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 3")
