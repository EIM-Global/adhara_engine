"""add source_uploads and jobs

Revision ID: c4e9f0a1b2d3
Revises: b7d1a2e3f456
Create Date: 2026-12-09 05:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'c4e9f0a1b2d3'
down_revision: Union[str, None] = 'b7d1a2e3f456'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'source_uploads',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('workspace_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=True),
        sa.Column('digest', sa.String(64), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('file_count', sa.Integer(), nullable=False),
        sa.Column('archive', sa.LargeBinary(), nullable=False),
        sa.Column('created_by', sa.String(255)),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index('ix_source_uploads_tenant_id', 'source_uploads', ['tenant_id'])
    op.create_index('ix_source_uploads_workspace_id', 'source_uploads', ['workspace_id'])
    op.create_index('ix_source_uploads_site_id', 'source_uploads', ['site_id'])

    op.create_table(
        'jobs',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('workspace_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False),
        sa.Column('name', sa.String(255), nullable=False),
        sa.Column('status', sa.String(16), nullable=False, server_default='pending'),
        sa.Column('upload_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('source_uploads.id', ondelete='SET NULL'), nullable=True),
        sa.Column('image', sa.String(512)),
        sa.Column('command', postgresql.JSONB()),
        sa.Column('env', postgresql.JSONB()),
        sa.Column('timeout_seconds', sa.Integer(), server_default='300'),
        sa.Column('memory_mb', sa.Integer(), server_default='512'),
        sa.Column('cpus', sa.String(8), server_default='1'),
        sa.Column('network', sa.Boolean(), server_default=sa.text('true')),
        sa.Column('image_ref', sa.String(512)),
        sa.Column('exit_code', sa.Integer()),
        sa.Column('logs', sa.Text()),
        sa.Column('build_logs', sa.Text()),
        sa.Column('error', sa.Text()),
        sa.Column('created_by', sa.String(255)),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column('started_at', sa.DateTime(timezone=True)),
        sa.Column('finished_at', sa.DateTime(timezone=True)),
    )
    op.create_index('ix_jobs_tenant_id', 'jobs', ['tenant_id'])
    op.create_index('ix_jobs_workspace_id', 'jobs', ['workspace_id'])


def downgrade() -> None:
    op.drop_index('ix_jobs_workspace_id', table_name='jobs')
    op.drop_index('ix_jobs_tenant_id', table_name='jobs')
    op.drop_table('jobs')
    op.drop_index('ix_source_uploads_site_id', table_name='source_uploads')
    op.drop_index('ix_source_uploads_workspace_id', table_name='source_uploads')
    op.drop_index('ix_source_uploads_tenant_id', table_name='source_uploads')
    op.drop_table('source_uploads')
