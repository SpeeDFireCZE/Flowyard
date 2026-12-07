# SPDX-License-Identifier: AGPL-3.0-or-later
"""Chat places

Plan 36, Task 1: the places the chat poller reads (a Telegram bot, a Discord channel).

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-04 20:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0038'
down_revision = '0037'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'chat_places',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=12), nullable=False),
        sa.Column('place', sa.String(length=128), nullable=False),
        sa.Column('cursor', sa.Text(), nullable=True),
        sa.Column('next_look_at', UTCDateTime(), nullable=False),
        sa.Column('last_look_at', UTCDateTime(), nullable=True),
        sa.Column('last_problem', sa.String(length=255), nullable=True),
        sa.Column('last_item', sa.JSON(), nullable=True),
        sa.Column('credential_id', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_chat_places')),
        sa.UniqueConstraint('kind', 'place', name='uq_chat_places_kind_place'),
    )


def downgrade() -> None:
    op.drop_table('chat_places')
