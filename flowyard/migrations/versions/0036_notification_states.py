# SPDX-License-Identifier: AGPL-3.0-or-later
"""Notification states

Plan 31, Task 4: whether one of the instance's own troubles is on now, so a notification goes out only on a change.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-04 02:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0036'
down_revision = '0035'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'notification_states',
        sa.Column('key', sa.String(length=200), nullable=False),
        sa.Column('failing', sa.Boolean(), nullable=False),
        sa.Column('changed_at', UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint('key', name=op.f('pk_notification_states')),
    )


def downgrade() -> None:
    op.drop_table('notification_states')
