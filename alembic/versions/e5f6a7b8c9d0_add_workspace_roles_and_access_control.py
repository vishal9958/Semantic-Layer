"""add workspace roles and access control

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-09-04 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e5f6a7b8c9d0'
down_revision: Union[str, Sequence[str], None] = 'd4e5f6a7b8c9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # ── Per-workspace membership + roles (real access-control boundary) ──────
    op.create_table(
        'workspace_members',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('role', sa.Enum('owner', 'editor', 'viewer', name='workspace_member_role'), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), onupdate=sa.func.now()),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.UniqueConstraint('workspace_id', 'user_id', name='uq_workspace_members_workspace_user'),
    )

    # Backfill: every existing workspace's owner_id becomes an 'owner' member.
    conn = op.get_bind()
    conn.execute(sa.text("""
        INSERT INTO workspace_members (id, workspace_id, user_id, role, created_at, updated_at)
        SELECT UUID(), id, owner_id, 'owner', NOW(), NOW()
        FROM workspaces WHERE owner_id IS NOT NULL
    """))

    # ── Service accounts (machine-to-machine identities) ──────────────────────
    op.add_column('users', sa.Column('is_service_account', sa.Boolean(), nullable=False, server_default=sa.false()))

    # ── Long-lived, revocable API keys (replace the mcp_token JWT / password
    #    fallback for external-application auth — see app/domain/mcp/service.py) ──
    op.create_table(
        'user_api_keys',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('label', sa.String(length=255), nullable=False),
        sa.Column('key_prefix', sa.String(length=16), nullable=False),
        sa.Column('key_hash', sa.String(length=64), nullable=False, unique=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now()),
        sa.Column('last_used_at', sa.DateTime(), nullable=True),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    )
    op.create_index('ix_user_api_keys_key_prefix', 'user_api_keys', ['key_prefix'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_user_api_keys_key_prefix', table_name='user_api_keys')
    op.drop_table('user_api_keys')
    op.drop_column('users', 'is_service_account')
    op.drop_table('workspace_members')
