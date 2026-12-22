"""add mongodb connection support

Revision ID: b7c8d9e0f1a2
Revises: e5f6a7b8c9d0
Create Date: 2026-09-09 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7c8d9e0f1a2'
down_revision: Union[str, Sequence[str], None] = 'e5f6a7b8c9d0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # ── MongoDB connections are configured via connection string, not
    #    discrete host/port/user/pass — add the new column and relax the
    #    existing ones (still required for the 4 SQL types, enforced at the
    #    Pydantic layer — see app/domain/connection/schemas.py). ──────────────
    op.add_column('connections', sa.Column('connection_string', sa.Text(), nullable=True))
    op.alter_column('connections', 'host', existing_type=sa.String(255), nullable=True)
    op.alter_column('connections', 'port', existing_type=sa.String(10), nullable=True)
    op.alter_column('connections', 'username', existing_type=sa.String(255), nullable=True)
    op.alter_column('connections', 'password', existing_type=sa.String(512), nullable=True)

    # ── Discriminator so NL query-example retrieval doesn't inject a SQL
    #    example into a Mongo generation prompt (or vice versa) in a workspace
    #    that has both kinds of connections — see app/domain/nl_to_sql/retrieval.py
    #    and app/domain/nl_to_mongo/generator.py. Defaults existing rows to
    #    "sql" (everything before this migration is SQL-only). ────────────────
    op.add_column(
        'query_examples',
        sa.Column('query_language', sa.String(20), nullable=False, server_default='sql'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('query_examples', 'query_language')
    # NOTE: will fail if any Mongo connection rows exist with NULL host/port/
    # username/password (expected for db_type=mongodb) — acceptable for a
    # dev-environment downgrade path, not meant to be run with live Mongo
    # connections present.
    op.alter_column('connections', 'password', existing_type=sa.String(512), nullable=False)
    op.alter_column('connections', 'username', existing_type=sa.String(255), nullable=False)
    op.alter_column('connections', 'port', existing_type=sa.String(10), nullable=False)
    op.alter_column('connections', 'host', existing_type=sa.String(255), nullable=False)
    op.drop_column('connections', 'connection_string')
