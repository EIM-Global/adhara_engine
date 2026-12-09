"""Release retention: pinned / pruned releases and per-site cleanup policy

Revision ID: a1c2e3f4b5d6
Revises: f7b8c9d0e1a2
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = 'a1c2e3f4b5d6'
down_revision = 'f7b8c9d0e1a2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('deployments', sa.Column('pinned', sa.Boolean(), nullable=False,
                                           server_default=sa.text('false')))
    op.add_column('deployments', sa.Column('pruned_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('sites', sa.Column('retention_policy', postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column('sites', 'retention_policy')
    op.drop_column('deployments', 'pruned_at')
    op.drop_column('deployments', 'pinned')
