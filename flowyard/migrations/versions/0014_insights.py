# SPDX-License-Identifier: AGPL-3.0-or-later
"""the sums of insights and the minutes a run saves

Design of runs, B8: insights_rollups (one row a workflow and an hour or a day) and
workflows.time_saved_minutes.

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-29 12:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('workflows') as batch:
        batch.add_column(sa.Column('time_saved_minutes', sa.Integer(), nullable=False, server_default='0'))
    op.create_table('insights_rollups',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('span', sa.String(length=4), nullable=False),
    sa.Column('bucket_start', sa.DateTime(timezone=True), nullable=False),
    sa.Column('succeeded', sa.BigInteger(), nullable=False),
    sa.Column('failed', sa.BigInteger(), nullable=False),
    sa.Column('canceled', sa.BigInteger(), nullable=False),
    sa.Column('duration_ms', sa.BigInteger(), nullable=False),
    sa.Column('other_runs', sa.BigInteger(), nullable=False),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_insights_rollups_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_insights_rollups')),
    sa.UniqueConstraint('workflow_id', 'span', 'bucket_start', name='uq_insights_rollups_workflow_id_span_bucket_start')
    )
    op.create_index('ix_insights_rollups_bucket_start', 'insights_rollups', ['bucket_start'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_insights_rollups_bucket_start', table_name='insights_rollups')
    op.drop_table('insights_rollups')
    with op.batch_alter_table('workflows') as batch:
        batch.drop_column('time_saved_minutes')
