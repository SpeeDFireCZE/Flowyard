# SPDX-License-Identifier: AGPL-3.0-or-later
"""Custom steps

Plan 59: custom_steps, each installed version of a custom step as its file was checked.

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-07 02:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0046'
down_revision = '0045'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'custom_steps',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('step_id', sa.String(length=80), nullable=False),
        sa.Column('version', sa.String(length=20), nullable=False),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('installed_by', sa.Integer(), nullable=True),
        sa.Column('installed_at', UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['installed_by'], ['users.id'], name=op.f('fk_custom_steps_installed_by_users'),
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_custom_steps')),
        sa.UniqueConstraint('step_id', 'version', name='uq_custom_steps_step_id_version'),
    )
    op.create_index(op.f('ix_custom_steps_step_id'), 'custom_steps', ['step_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_custom_steps_step_id'), table_name='custom_steps')
    op.drop_table('custom_steps')
