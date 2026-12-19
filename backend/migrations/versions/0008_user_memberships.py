"""Human identities and exact organization roles. No accounts are seeded."""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_identities",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("issuer", sa.String(512), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True)),
        sa.Column("disabled_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("issuer", "subject", name="uq_user_issuer_subject"),
        sa.CheckConstraint("length(trim(issuer)) BETWEEN 1 AND 512 AND issuer = trim(issuer)", name="ck_user_issuer"),
        sa.CheckConstraint("length(trim(subject)) BETWEEN 1 AND 255 AND subject = trim(subject)", name="ck_user_subject"),
    )
    op.create_table(
        "organization_memberships",
        sa.Column("organization_id", sa.String(36), sa.ForeignKey("organizations.id"), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("user_identities.id"), primary_key=True),
        sa.Column("role", sa.String(8), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("disabled_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("role IN ('ADMIN', 'REVIEWER')", name="ck_membership_role"),
    )
    op.create_index("ix_organization_memberships_user_id", "organization_memberships", ["user_id"])
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 7")


def downgrade() -> None:
    op.drop_table("organization_memberships")
    op.drop_table("user_identities")
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 6")
