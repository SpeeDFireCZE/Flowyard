# SPDX-License-Identifier: AGPL-3.0-or-later
"""a run to a step, and the data of the last run it takes

Spec 2026-11-29-flowyard-run-to-a-step-and-data-steps-design.md (plan 19, Task 3): executions.stop_at
and executions.reused, execution_steps.reused, webhook_tests.stop_at.

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-29 05:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0018'
down_revision = '0017'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('executions') as batch:
        batch.add_column(sa.Column('stop_at', sa.String(length=64), nullable=True))
        batch.add_column(sa.Column('reused', sa.JSON(), nullable=True))
    with op.batch_alter_table('execution_steps') as batch:
        batch.add_column(sa.Column('reused', sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table('webhook_tests') as batch:
        batch.add_column(sa.Column('stop_at', sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('webhook_tests') as batch:
        batch.drop_column('stop_at')
    with op.batch_alter_table('execution_steps') as batch:
        batch.drop_column('reused')
    with op.batch_alter_table('executions') as batch:
        batch.drop_column('reused')
        batch.drop_column('stop_at')
