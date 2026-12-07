# SPDX-License-Identifier: AGPL-3.0-or-later
"""the parent of a called run, and how many times a step of a loop ran

Spec 2026-11-29-flowyard-flow-control-design.md (plan 20, Task 1): executions.parent_execution_id (the
run whose Run a workflow started it) and call_depth (how many runs called it, one after the other),
execution_steps.times (the batches of a loop a step ran).

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-29 12:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0019'
down_revision = '0018'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite makes the table again for the foreign key: AUTOINCREMENT goes with it (review of plan 12, M8)
    with op.batch_alter_table('executions', table_kwargs={'sqlite_autoincrement': True}) as batch:
        batch.add_column(sa.Column('parent_execution_id', sa.Integer(), nullable=True))
        batch.create_foreign_key('fk_executions_parent_execution_id_executions', 'executions',
                                 ['parent_execution_id'], ['id'], ondelete='SET NULL')
        batch.create_index('ix_executions_parent_execution_id', ['parent_execution_id'])
        batch.add_column(sa.Column('call_depth', sa.Integer(), nullable=False, server_default='0'))
    with op.batch_alter_table('execution_steps') as batch:
        batch.add_column(sa.Column('times', sa.Integer(), nullable=False, server_default='1'))


def downgrade() -> None:
    with op.batch_alter_table('execution_steps') as batch:
        batch.drop_column('times')
    with op.batch_alter_table('executions', table_kwargs={'sqlite_autoincrement': True}) as batch:
        batch.drop_column('call_depth')
        batch.drop_index('ix_executions_parent_execution_id')
        batch.drop_constraint('fk_executions_parent_execution_id_executions', type_='foreignkey')
        batch.drop_column('parent_execution_id')
