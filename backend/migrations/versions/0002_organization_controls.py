"""Add emergency execution controls and initialize existing organizations."""

from alembic import op
import sqlalchemy as sa


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "organization_controls",
        sa.Column("organization_id", sa.String(36), sa.ForeignKey("organizations.id"), primary_key=True),
        sa.Column("execution_paused", sa.Boolean(create_constraint=True, name="ck_control_pause"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("operator_id", sa.String(64)),
        sa.Column("reason", sa.String(1000)),
        sa.CheckConstraint("version >= 1", name="ck_control_version"),
    )
    op.execute(sa.text(
        "INSERT INTO organization_controls (organization_id, execution_paused, version, updated_at) "
        "SELECT id, FALSE, 1, CURRENT_TIMESTAMP FROM organizations"
    ))
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 1")


def downgrade() -> None:
    op.drop_table("organization_controls")
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 0")
