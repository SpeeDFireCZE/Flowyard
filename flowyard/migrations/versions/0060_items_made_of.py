# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which item an item was made of (plan 89, task 8): execution_steps.made_of, for `origin` in the expressions of a run that takes
the data of the last one; none in the records there are.

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-28 09:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0060'
down_revision = '0059'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("execution_steps") as batch:
        batch.add_column(sa.Column("made_of", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("execution_steps") as batch:
        batch.drop_column("made_of")
