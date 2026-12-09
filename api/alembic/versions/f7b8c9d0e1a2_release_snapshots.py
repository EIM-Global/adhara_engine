"""release snapshots: deployment trigger/config_snapshot, pipeline run options

Revision ID: f7b8c9d0e1a2
Revises: e6a7b8c9d0f1
Create Date: 2026-12-09 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'f7b8c9d0e1a2'
down_revision: Union[str, None] = 'e6a7b8c9d0f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('deployments', sa.Column('trigger', sa.String(32), nullable=True))
    op.add_column('deployments', sa.Column('config_snapshot', postgresql.JSONB(), nullable=True))
    op.add_column('deployments', sa.Column('restored_from_version', sa.Integer(), nullable=True))
    op.add_column('pipeline_runs', sa.Column('options', postgresql.JSONB(), nullable=True))
    # The live release of each site runs with the site's current config: record it,
    # so rolling back to it after the next change restores that config too.
    op.execute("""
        UPDATE deployments d
           SET config_snapshot = jsonb_build_object(
                   'container_port', s.container_port,
                   'health_check_path', s.health_check_path,
                   'runtime_env', COALESCE(s.runtime_env::jsonb, '{}'::jsonb))
          FROM sites s
         WHERE s.current_deployment_id = d.id
    """)
    # Only the release a site is running on is "live"; older ones that were
    # never retired become "rolled_back" (previous), which keeps them as
    # rollback targets.
    op.execute("""
        UPDATE deployments d
           SET status = 'rolled_back'
          FROM sites s
         WHERE d.site_id = s.id AND d.status = 'live'
           AND d.id IS DISTINCT FROM s.current_deployment_id
    """)


def downgrade() -> None:
    op.drop_column('pipeline_runs', 'options')
    op.drop_column('deployments', 'restored_from_version')
    op.drop_column('deployments', 'config_snapshot')
    op.drop_column('deployments', 'trigger')
