"""Сохраняемый чек-лист шагов интерактивного задания."""
from alembic import op
import sqlalchemy as sa

revision = 'j3c4d5e6f7g8'
down_revision = 'i2b3c4d5e6f7'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('item_completions', sa.Column('step_checks', sa.JSON(), nullable=False, server_default='[]'))


def downgrade() -> None:
    op.drop_column('item_completions', 'step_checks')
