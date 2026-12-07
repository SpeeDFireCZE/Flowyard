# SPDX-License-Identifier: AGPL-3.0-or-later
"""The console lines of a step

Plan 39, Task 2: execution_steps.log, the lines Code wrote with console (null: none).

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-05 01:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0040'
down_revision = '0039'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('execution_steps') as batch_op:
        batch_op.add_column(sa.Column('log', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('execution_steps') as batch_op:
        batch_op.drop_column('log')
