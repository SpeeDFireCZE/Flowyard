# SPDX-License-Identifier: AGPL-3.0-or-later
"""An account's own choices of the interface

Plan 51: user_preferences (the side panel folded or expanded), apart from users.

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-05 22:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0044'
down_revision = '0043'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'user_preferences',
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('sidebar', sa.String(length=12), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_user_preferences_user_id_users'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id', name=op.f('pk_user_preferences')),
    )


def downgrade() -> None:
    op.drop_table('user_preferences')
