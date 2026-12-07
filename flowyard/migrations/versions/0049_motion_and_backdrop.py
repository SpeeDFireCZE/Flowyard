# SPDX-License-Identifier: AGPL-3.0-or-later
"""An account's motion and background

The owner, 7. 12.: an account turns motion on or off (none: as the system asks) and chooses a lively or a calm
background (none: as the page has it), kept with its other choices of the interface (user_preferences).

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-07 22:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0049'
down_revision = '0048'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('user_preferences') as batch:
        batch.add_column(sa.Column('motion', sa.String(length=8), nullable=True))
        batch.add_column(sa.Column('backdrop', sa.String(length=8), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('user_preferences') as batch:
        batch.drop_column('backdrop')
        batch.drop_column('motion')
