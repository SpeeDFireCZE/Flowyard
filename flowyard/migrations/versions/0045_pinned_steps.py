# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pinned data kept with the workflow

Plan 53: pinned_steps, a step's pinned output for the editor's runs, kept across reloads.

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-06 00:30:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0045'
down_revision = '0044'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'pinned_steps',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('workflow_id', sa.Integer(), nullable=False),
        sa.Column('node_id', sa.String(length=64), nullable=False),
        sa.Column('outputs', sa.JSON(), nullable=False),
        sa.Column('pinned_by', sa.Integer(), nullable=True),
        sa.Column('pinned_at', UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_pinned_steps_workflow_id_workflows'),
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['pinned_by'], ['users.id'], name=op.f('fk_pinned_steps_pinned_by_users'),
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_pinned_steps')),
        sa.UniqueConstraint('workflow_id', 'node_id', name='uq_pinned_steps_workflow_id_node_id'),
    )
    op.create_index(op.f('ix_pinned_steps_workflow_id'), 'pinned_steps', ['workflow_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_pinned_steps_workflow_id'), table_name='pinned_steps')
    op.drop_table('pinned_steps')
