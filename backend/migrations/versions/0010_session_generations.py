"""Organization-scoped emergency session recovery."""
from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "session_generations",
        sa.Column("organization_id", sa.String(36), sa.ForeignKey("organizations.id"), primary_key=True),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.CheckConstraint("generation > 0", name="ck_session_generation_positive"),
    )
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 9")


def downgrade() -> None:
    op.drop_table("session_generations")
    if op.get_context().dialect.name == "sqlite":
        op.execute("PRAGMA user_version = 8")
