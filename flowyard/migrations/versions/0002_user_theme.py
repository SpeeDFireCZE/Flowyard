# SPDX-License-Identifier: AGPL-3.0-or-later
"""user theme

Each user's theme: users.theme is 'dark', 'light' or NULL (the default, dark). Existing users
get NULL, so nothing changes for them until they choose.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-26 12:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('theme', sa.String(length=10), nullable=True))


def downgrade() -> None:
    # On SQLite a batch rebuild of users; safe for user_sessions, see migrations/env.py.
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('theme')
