"""Optional tenant-wide refund limits."""

import sqlalchemy as sa
from alembic import op


revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column in ("daily_refund_limit", "monthly_refund_limit"):
        op.add_column("organization_controls", sa.Column(column, sa.String(32)))
    if op.get_bind().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 6")


def downgrade() -> None:
    for column in ("daily_refund_limit", "monthly_refund_limit"):
        op.drop_column("organization_controls", column)
    if op.get_bind().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 5")
