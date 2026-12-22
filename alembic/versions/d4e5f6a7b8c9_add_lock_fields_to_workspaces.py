"""add lock fields to workspaces

Revision ID: d4e5f6a7b8c9
Revises: c56d9fcfc828
Create Date: 2026-09-03 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd4e5f6a7b8c9'
down_revision: Union[str, Sequence[str], None] = 'c56d9fcfc828'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('workspaces', sa.Column('is_locked', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('workspaces', sa.Column('lock_secret_hash', sa.String(length=255), nullable=True))
    op.add_column('workspaces', sa.Column('locked_at', sa.DateTime(), nullable=True))
    op.add_column('workspaces', sa.Column('locked_by_user_id', sa.String(length=36), nullable=True))
    op.create_foreign_key(
        'fk_workspaces_locked_by_user_id_users',
        'workspaces', 'users',
        ['locked_by_user_id'], ['id'],
        ondelete='SET NULL',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('fk_workspaces_locked_by_user_id_users', 'workspaces', type_='foreignkey')
    op.drop_column('workspaces', 'locked_by_user_id')
    op.drop_column('workspaces', 'locked_at')
    op.drop_column('workspaces', 'lock_secret_hash')
    op.drop_column('workspaces', 'is_locked')
