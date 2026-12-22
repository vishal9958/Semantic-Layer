"""drop disable_question_decomposition from workspaces

Revision ID: d1e2f3a4b5c6
Revises: c9d0e1f2a3b4
Create Date: 2026-10-16 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd1e2f3a4b5c6'
down_revision: Union[str, Sequence[str], None] = 'c9d0e1f2a3b4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_column('workspaces', 'disable_question_decomposition')


def downgrade() -> None:
    """Downgrade schema."""
    op.add_column('workspaces', sa.Column('disable_question_decomposition', sa.Boolean(), nullable=True))
