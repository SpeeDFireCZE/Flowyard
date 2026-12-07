# SPDX-License-Identifier: AGPL-3.0-or-later
"""the switches and settings of a workflow's triggers

Design of runs, B3 and B4: Schedule in UAT, the Workflow on error, and the state of each schedule.

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-29 08:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('workflows') as batch:
        batch.add_column(sa.Column('uat_schedule_enabled', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column('error_workflow_id', sa.Integer(), nullable=True))
        batch.create_foreign_key(op.f('fk_workflows_error_workflow_id_workflows'), 'workflows', ['error_workflow_id'],
                                 ['id'], ondelete='SET NULL')
        batch.add_column(sa.Column('error_workflow_set_by', sa.Integer(), nullable=True))
        batch.create_foreign_key(op.f('fk_workflows_error_workflow_set_by_users'), 'users', ['error_workflow_set_by'],
                                 ['id'], ondelete='SET NULL')
    op.create_table('schedule_states',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('node_id', sa.String(length=64), nullable=False),
    sa.Column('environment', sa.String(length=12), nullable=False),
    sa.Column('signature', sa.String(length=128), nullable=False),
    sa.Column('next_run_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_schedule_states_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_schedule_states')),
    sa.UniqueConstraint('workflow_id', 'node_id', 'environment', name='uq_schedule_states_workflow_id_node_id_environment')
    )
    op.create_index(op.f('ix_schedule_states_workflow_id'), 'schedule_states', ['workflow_id'], unique=False)
    op.create_index('ix_executions_error_of_execution_id', 'executions', ['error_of_execution_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_executions_error_of_execution_id', table_name='executions')
    op.drop_index(op.f('ix_schedule_states_workflow_id'), table_name='schedule_states')
    op.drop_table('schedule_states')
    with op.batch_alter_table('workflows') as batch:
        batch.drop_constraint(op.f('fk_workflows_error_workflow_set_by_users'), type_='foreignkey')
        batch.drop_column('error_workflow_set_by')
        batch.drop_constraint(op.f('fk_workflows_error_workflow_id_workflows'), type_='foreignkey')
        batch.drop_column('error_workflow_id')
        batch.drop_column('uat_schedule_enabled')
