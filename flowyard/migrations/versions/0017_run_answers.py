# SPDX-License-Identifier: AGPL-3.0-or-later
"""executions.response: the answer of a run's Respond to webhook

Spec 2026-11-29-flowyard-more-steps-design.md (plan 18, Task 6).

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-29 01:30:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0017'
down_revision = '0016'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('executions') as batch:
        batch.add_column(sa.Column('response', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('executions') as batch:
        batch.drop_column('response')
