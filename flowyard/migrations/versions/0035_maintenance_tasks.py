# SPDX-License-Identifier: AGPL-3.0-or-later
"""Maintenance tasks

Plan 30, Task 5: the instance's maintenance tasks (Backup the first): a lease so one runs at a time across processes,
and how its last run ended.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-04 03:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0035'
down_revision = '0034'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'maintenance_tasks',
        sa.Column('name', sa.String(length=40), nullable=False),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('lease_until', UTCDateTime(), nullable=True),
        sa.Column('lease_by', sa.String(length=64), nullable=True),
        sa.Column('last_started_at', UTCDateTime(), nullable=True),
        sa.Column('last_ended_at', UTCDateTime(), nullable=True),
        sa.Column('outcome', sa.String(length=12), nullable=True),
        sa.Column('message', sa.Text(), nullable=True),
        sa.Column('message_values', sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint('name', name=op.f('pk_maintenance_tasks')),
    )


def downgrade() -> None:
    op.drop_table('maintenance_tasks')
