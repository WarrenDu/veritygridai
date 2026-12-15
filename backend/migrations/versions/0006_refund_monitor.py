"""Persist the retry schedule for unresolved holds and Stripe test events."""

import sqlalchemy as sa
from alembic import op


revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("downstream_refunds", "stripe_test_events"):
        op.add_column(table, sa.Column("monitor_attempts", sa.Integer(), nullable=False, server_default="0"))
        op.add_column(table, sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True))
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 5")


def downgrade() -> None:
    for table in ("downstream_refunds", "stripe_test_events"):
        op.drop_column(table, "next_check_at")
        op.drop_column(table, "monitor_attempts")
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 4")
