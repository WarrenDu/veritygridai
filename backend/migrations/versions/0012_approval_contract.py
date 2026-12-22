"""Preserve the contract and reason shown to a reviewer."""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Never reconstruct historical approvals from today's registration.
    existing = set()
    if op.get_context().dialect.name == "sqlite":
        # Local startup may already have upgraded the file before Alembic runs.
        existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("approval_requests")}
    for name, size in (("tool_version", 50), ("side_effect", 32), ("approval_reason", 64)):
        if name not in existing:
            op.add_column("approval_requests", sa.Column(name, sa.String(size), nullable=True))
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 11")


def downgrade() -> None:
    for column in ("approval_reason", "side_effect", "tool_version"):
        op.drop_column("approval_requests", column)
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 10")
