# SPDX-License-Identifier: AGPL-3.0-or-later
"""Custom step drafts

Plan 60: custom_step_drafts, the steps being made in Flowyard.

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-07 12:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0047'
down_revision = '0046'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'custom_step_drafts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('from_version', sa.String(length=20), nullable=True),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('updated_by', sa.Integer(), nullable=True),
        sa.Column('updated_at', UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_custom_step_drafts_created_by_users'),
                                ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['updated_by'], ['users.id'], name=op.f('fk_custom_step_drafts_updated_by_users'),
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_custom_step_drafts')),
    )
    op.create_index(op.f('ix_custom_step_drafts_created_by'), 'custom_step_drafts', ['created_by'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_custom_step_drafts_created_by'), table_name='custom_step_drafts')
    op.drop_table('custom_step_drafts')
