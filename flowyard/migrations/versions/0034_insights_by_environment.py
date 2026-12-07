# SPDX-License-Identifier: AGPL-3.0-or-later
"""Insights by environment

Plan 30, Task 1 (the owner, 3. 12.): the sums of Insights by environment (insights_rollups.environment); the rows
before it are production's (their counts were production's; "other runs" stays as it was).

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-04 02:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0034'
down_revision = '0033'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('insights_rollups') as batch:
        batch.add_column(sa.Column('environment', sa.String(length=12), nullable=False, server_default='production'))
        batch.drop_constraint('uq_insights_rollups_workflow_id_span_bucket_start', type_='unique')
        batch.create_unique_constraint('uq_insights_rollups_workflow_id_environment_span_bucket_start',
                                       ['workflow_id', 'environment', 'span', 'bucket_start'])


def downgrade() -> None:
    op.execute("DELETE FROM insights_rollups WHERE environment <> 'production'")
    with op.batch_alter_table('insights_rollups') as batch:
        batch.drop_constraint('uq_insights_rollups_workflow_id_environment_span_bucket_start', type_='unique')
        batch.create_unique_constraint('uq_insights_rollups_workflow_id_span_bucket_start',
                                       ['workflow_id', 'span', 'bucket_start'])
        batch.drop_column('environment')
