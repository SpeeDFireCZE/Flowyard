# SPDX-License-Identifier: AGPL-3.0-or-later
"""Requests of the kind form

Plan 49, Task 4: approvals.kind (approval | form), approvals.form (the form it shows), approvals.values (sent).

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-05 12:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0043'
down_revision = '0042'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('approvals') as batch_op:
        batch_op.add_column(sa.Column('kind', sa.String(length=12), nullable=False, server_default='approval'))
        batch_op.add_column(sa.Column('form', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('values', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('approvals') as batch_op:
        batch_op.drop_column('values')
        batch_op.drop_column('form')
        batch_op.drop_column('kind')
