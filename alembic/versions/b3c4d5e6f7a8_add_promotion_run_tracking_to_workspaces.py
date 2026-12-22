"""add promotion run tracking to workspaces

Revision ID: b3c4d5e6f7a8
Revises: a2b3c4d5e6f7
Create Date: 2026-09-11 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b3c4d5e6f7a8'
down_revision: Union[str, Sequence[str], None] = 'a2b3c4d5e6f7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('workspaces', sa.Column(
        'promotion_status', sa.Enum('running', 'succeeded', 'failed', name='workspace_promotion_status'),
        nullable=True,
    ))
    op.add_column('workspaces', sa.Column('promotion_progress', sa.Integer(), nullable=True))
    op.add_column('workspaces', sa.Column('promotion_total', sa.Integer(), nullable=True))
    op.add_column('workspaces', sa.Column('promotion_current_stage', sa.String(length=128), nullable=True))
    op.add_column('workspaces', sa.Column('promotion_error', sa.Text(), nullable=True))
    op.add_column('workspaces', sa.Column('promotion_result_json', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('workspaces', 'promotion_result_json')
    op.drop_column('workspaces', 'promotion_error')
    op.drop_column('workspaces', 'promotion_current_stage')
    op.drop_column('workspaces', 'promotion_total')
    op.drop_column('workspaces', 'promotion_progress')
    op.drop_column('workspaces', 'promotion_status')
