"""add calendar to workspaces

workspaces.calendar: the organisation's calendar rules (fiscal-year start, timezone, week start, ...) as a JSON object,
validated by app.domain.workspace.calendar.CalendarSettings. NULL = not configured (clients use their own fallback).
Additive and nullable: the previous code keeps working against the new schema.

Revision ID: a4d8c2e6b0f3
Revises: d1e2f3a4b5c6
Create Date: 2026-10-22 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a4d8c2e6b0f3'
down_revision: Union[str, Sequence[str], None] = 'd1e2f3a4b5c6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('workspaces', sa.Column('calendar', sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('workspaces', 'calendar')
