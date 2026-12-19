"""Server-side human session state, with no authentication endpoints."""
import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "operator_sessions",
        sa.Column("token_digest", sa.String(64), primary_key=True),
        sa.Column("csrf_digest", sa.String(64), nullable=False),
        sa.Column("organization_id", sa.String(36), nullable=False),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("role", sa.String(8), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("idle_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["organization_id", "user_id"],
                                ["organization_memberships.organization_id", "organization_memberships.user_id"]),
        sa.CheckConstraint("role IN ('ADMIN', 'REVIEWER')", name="ck_session_role"),
        sa.CheckConstraint("issued_at < idle_until AND idle_until <= expires_at", name="ck_session_window"),
        sa.CheckConstraint("length(token_digest) = 64 AND length(csrf_digest) = 64", name="ck_session_digests"),
    )
    op.create_index("ix_operator_sessions_user_id", "operator_sessions", ["user_id"])
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 8")


def downgrade() -> None:
    op.drop_table("operator_sessions")
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 7")
