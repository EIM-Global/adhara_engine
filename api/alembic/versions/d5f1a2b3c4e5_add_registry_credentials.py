"""add registry_credentials

Revision ID: d5f1a2b3c4e5
Revises: c4e9f0a1b2d3
Create Date: 2026-12-09 06:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'd5f1a2b3c4e5'
down_revision: Union[str, None] = 'c4e9f0a1b2d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'registry_credentials',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('workspace_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=True),
        sa.Column('registry', sa.String(255), nullable=False),
        sa.Column('username', sa.String(255), nullable=False),
        sa.Column('password_encrypted', sa.Text(), nullable=False),
        sa.Column('created_by', sa.String(255)),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index('ix_registry_credentials_tenant_id', 'registry_credentials', ['tenant_id'])
    op.create_index('ix_registry_credentials_workspace_id', 'registry_credentials', ['workspace_id'])
    op.create_index('uq_registry_cred_workspace', 'registry_credentials', ['workspace_id', 'registry'],
                    unique=True, postgresql_where=sa.text('workspace_id IS NOT NULL'))
    op.create_index('uq_registry_cred_tenant', 'registry_credentials', ['tenant_id', 'registry'],
                    unique=True, postgresql_where=sa.text('workspace_id IS NULL'))


def downgrade() -> None:
    op.drop_table('registry_credentials')
