"""Add EGE learning item type and attempt history."""
from alembic import op
import sqlalchemy as sa

revision = "j2k3l4m5n6o7"
down_revision = "i2b3c4d5e6f7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute("ALTER TYPE learningitemtype ADD VALUE IF NOT EXISTS 'EGE_TASK'")
    op.create_table(
        "ege_attempts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False, index=True),
        sa.Column("item_id", sa.Integer(), sa.ForeignKey("learning_items.id"), nullable=False, index=True),
        sa.Column("answer", sa.String(length=255), nullable=False),
        sa.Column("score", sa.Float(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("ege_attempts")
