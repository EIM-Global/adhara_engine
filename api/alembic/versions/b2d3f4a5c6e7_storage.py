"""Storage connections and site mounts

Revision ID: b2d3f4a5c6e7
Revises: a1c2e3f4b5d6
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = 'b2d3f4a5c6e7'
down_revision = 'a1c2e3f4b5d6'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'storage_connections',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('workspace_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=True),
        sa.Column('name', sa.String(63), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('description', sa.String(255)),
        sa.Column('config', postgresql.JSONB(), nullable=False, server_default='{}'),
        sa.Column('secret_encrypted', sa.Text()),
        sa.Column('last_check_at', sa.DateTime(timezone=True)),
        sa.Column('last_check_ok', sa.Boolean()),
        sa.Column('last_check_message', sa.Text()),
        sa.Column('created_by', sa.String(255)),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index('ix_storage_connections_tenant_id', 'storage_connections', ['tenant_id'])
    op.create_index('ix_storage_connections_workspace_id', 'storage_connections', ['workspace_id'])
    op.create_index('uq_storage_workspace_name', 'storage_connections', ['workspace_id', 'name'],
                    unique=True, postgresql_where=sa.text('workspace_id IS NOT NULL'))
    op.create_index('uq_storage_tenant_name', 'storage_connections', ['tenant_id', 'name'],
                    unique=True, postgresql_where=sa.text('workspace_id IS NULL'))

    op.create_table(
        'site_mounts',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('site_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('storage_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('storage_connections.id'), nullable=False),
        sa.Column('mode', sa.String(8), nullable=False, server_default='mount'),
        sa.Column('mount_path', sa.String(255), nullable=False),
        sa.Column('sub_path', sa.String(255), nullable=False, server_default=''),
        sa.Column('read_only', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('env_prefix', sa.String(63)),
        sa.Column('standard_env', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('created_by', sa.String(255)),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index('ix_site_mounts_site_id', 'site_mounts', ['site_id'])
    op.create_index('ix_site_mounts_storage_id', 'site_mounts', ['storage_id'])
    op.create_index('uq_site_mount_path', 'site_mounts', ['site_id', 'mount_path'], unique=True)


def downgrade() -> None:
    op.drop_table('site_mounts')
    op.drop_table('storage_connections')
