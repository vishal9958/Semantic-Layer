"""add environment and promotion link to workspaces

Revision ID: a2b3c4d5e6f7
Revises: b7c8d9e0f1a2
Create Date: 2026-09-09 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a2b3c4d5e6f7'
down_revision: Union[str, Sequence[str], None] = 'b7c8d9e0f1a2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('workspaces', sa.Column(
        'environment', sa.Enum('development', 'uat', 'production', name='workspace_environment'),
        nullable=True,
    ))
    op.add_column('workspaces', sa.Column('promoted_from_id', sa.String(length=36), nullable=True))
    op.create_foreign_key(
        'fk_workspaces_promoted_from_id_workspaces',
        'workspaces', 'workspaces',
        ['promoted_from_id'], ['id'],
        ondelete='SET NULL',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('fk_workspaces_promoted_from_id_workspaces', 'workspaces', type_='foreignkey')
    op.drop_column('workspaces', 'promoted_from_id')
    op.drop_column('workspaces', 'environment')
