# SPDX-License-Identifier: AGPL-3.0-or-later
"""runs of workflows, their steps and files

Design of runs, B1 and B12: a run with the copy of the definition it ran, the record of each step,
the files its items carried. All go with their workflow (ON DELETE CASCADE).

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-28 12:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('executions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('environment', sa.String(length=12), nullable=False),
    sa.Column('trigger_type', sa.String(length=64), nullable=False),
    sa.Column('start_node_id', sa.String(length=64), nullable=False),
    sa.Column('version_number', sa.Integer(), nullable=True),
    sa.Column('definition', sa.JSON(), nullable=False),
    sa.Column('start_items', sa.JSON(), nullable=False),
    sa.Column('triggered_by', sa.Integer(), nullable=True),
    sa.Column('status', sa.String(length=12), nullable=False),
    sa.Column('queued_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('duration_ms', sa.BigInteger(), nullable=True),
    sa.Column('error_message', sa.Text(), nullable=True),
    sa.Column('error_values', sa.JSON(), nullable=True),
    sa.Column('error_node_id', sa.String(length=64), nullable=True),
    sa.Column('cancel_requested', sa.Boolean(), nullable=False),
    sa.Column('worker_id', sa.String(length=64), nullable=True),
    sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('error_of_execution_id', sa.Integer(), nullable=True),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_executions_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['triggered_by'], ['users.id'], name=op.f('fk_executions_triggered_by_users'),
                            ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['error_of_execution_id'], ['executions.id'],
                            name=op.f('fk_executions_error_of_execution_id_executions'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_executions')),
    sqlite_autoincrement=True
    )
    op.create_index('ix_executions_workflow_id_queued_at', 'executions', ['workflow_id', 'queued_at'], unique=False)
    op.create_index('ix_executions_status_lease_until', 'executions', ['status', 'lease_until'], unique=False)
    op.create_table('execution_steps',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('execution_id', sa.Integer(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('node_id', sa.String(length=64), nullable=False),
    sa.Column('node_name', sa.Text(), nullable=False),
    sa.Column('node_type', sa.String(length=64), nullable=False),
    sa.Column('status', sa.String(length=12), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('duration_ms', sa.BigInteger(), nullable=False),
    sa.Column('input', sa.JSON(), nullable=False),
    sa.Column('input_count', sa.BigInteger(), nullable=False),
    sa.Column('input_shown', sa.BigInteger(), nullable=False),
    sa.Column('outputs', sa.JSON(), nullable=False),
    sa.Column('output_counts', sa.JSON(), nullable=False),
    sa.Column('outputs_shown', sa.JSON(), nullable=False),
    sa.Column('error', sa.JSON(), nullable=True),
    sa.ForeignKeyConstraint(['execution_id'], ['executions.id'],
                            name=op.f('fk_execution_steps_execution_id_executions'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_execution_steps'))
    )
    op.create_index(op.f('ix_execution_steps_execution_id'), 'execution_steps', ['execution_id'], unique=False)
    op.create_table('run_files',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('execution_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=255), nullable=False),
    sa.Column('mime', sa.String(length=255), nullable=False),
    sa.Column('size', sa.BigInteger(), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['execution_id'], ['executions.id'], name=op.f('fk_run_files_execution_id_executions'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_run_files'))
    )
    op.create_index(op.f('ix_run_files_execution_id'), 'run_files', ['execution_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_run_files_execution_id'), table_name='run_files')
    op.drop_table('run_files')
    op.drop_index(op.f('ix_execution_steps_execution_id'), table_name='execution_steps')
    op.drop_table('execution_steps')
    op.drop_index('ix_executions_status_lease_until', table_name='executions')
    op.drop_index('ix_executions_workflow_id_queued_at', table_name='executions')
    op.drop_table('executions')
