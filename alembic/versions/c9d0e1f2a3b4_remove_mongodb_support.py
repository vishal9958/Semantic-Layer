"""remove mongodb support

Revision ID: c9d0e1f2a3b4
Revises: b3c4d5e6f7a8
Create Date: 2026-10-16 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c9d0e1f2a3b4'
down_revision: Union[str, Sequence[str], None] = 'b3c4d5e6f7a8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("DELETE FROM query_examples WHERE query_language = 'mongo_pipeline'")
    op.drop_column('query_examples', 'query_language')

    # Mongo connections have NULL host/port/username/password; remove them
    # (db_tables cascade) so the NOT NULL constraints can be restored.
    op.execute("DELETE FROM connections WHERE db_type = 'mongodb'")
    op.alter_column('connections', 'host', existing_type=sa.String(255), nullable=False)
    op.alter_column('connections', 'port', existing_type=sa.String(10), nullable=False)
    op.alter_column('connections', 'username', existing_type=sa.String(255), nullable=False)
    op.alter_column('connections', 'password', existing_type=sa.String(512), nullable=False)
    op.drop_column('connections', 'connection_string')


def downgrade() -> None:
    """Downgrade schema."""
    op.add_column('connections', sa.Column('connection_string', sa.Text(), nullable=True))
    op.alter_column('connections', 'host', existing_type=sa.String(255), nullable=True)
    op.alter_column('connections', 'port', existing_type=sa.String(10), nullable=True)
    op.alter_column('connections', 'username', existing_type=sa.String(255), nullable=True)
    op.alter_column('connections', 'password', existing_type=sa.String(512), nullable=True)
    op.add_column(
        'query_examples',
        sa.Column('query_language', sa.String(20), nullable=False, server_default='sql'),
    )
