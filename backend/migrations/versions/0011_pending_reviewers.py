"""Stage independently verified reviewers without granting access."""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_reviewers",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("organization_id", sa.String(36), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("issuer", sa.String(512), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("issuer", "subject", name="uq_pending_reviewer_identity"),
    )
    op.create_index("ix_pending_reviewers_organization_id", "pending_reviewers", ["organization_id"])
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 10")


def downgrade() -> None:
    op.drop_table("pending_reviewers")
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 9")
