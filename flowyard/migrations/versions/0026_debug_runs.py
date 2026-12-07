# SPDX-License-Identifier: AGPL-3.0-or-later
"""debug runs, and a run up to a step without it

Spec 2026-11-29-flowyard-debug-runs-design.md (plan 26): every run to a step is a debug run, listed nowhere
among the runs (executions.debug); a run, or a listened call, may stop before its step (stop_before). Columns
added only: the executions are not made again, so their AUTOINCREMENT on SQLite stays.

Revision ID: 0026
Revises: 0025
Create Date: 2026-11-29 20:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0026'
down_revision = '0025'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('executions', sa.Column('debug', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('executions', sa.Column('stop_before', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('webhook_tests', sa.Column('stop_before', sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    # SQLite drops a column by making the table again: say AUTOINCREMENT so that the executions keep it
    with op.batch_alter_table('webhook_tests') as batch:
        batch.drop_column('stop_before')
    with op.batch_alter_table('executions', table_kwargs={'sqlite_autoincrement': True}) as batch:
        batch.drop_column('stop_before')
        batch.drop_column('debug')
