"""Persist versioned learner practice without changing official grades."""
import sqlalchemy as sa
from alembic import op

revision = "l5m6n7o8p9q0"
down_revision = "k4l5m6n7o8p9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "interactive_progress",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("item_id", sa.Integer(), sa.ForeignKey("learning_items.id", ondelete="CASCADE"), nullable=False),
        sa.Column("course_version_id", sa.Integer(), sa.ForeignKey("course_versions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision", sa.String(64), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "item_id", "revision", name="uq_interactive_progress_revision"),
    )
    op.create_index("ix_interactive_progress_user_id", "interactive_progress", ["user_id"])
    op.create_index("ix_interactive_progress_item_id", "interactive_progress", ["item_id"])


def downgrade() -> None:
    op.drop_table("interactive_progress")
