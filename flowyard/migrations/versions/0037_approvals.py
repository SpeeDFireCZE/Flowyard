# SPDX-License-Identifier: AGPL-3.0-or-later
"""Approvals

Plan 35, Task 2: the requests of the step Approval, and the working time of a run that waited.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-04 16:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0037'
down_revision = '0036'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('executions') as batch_op:
        batch_op.add_column(sa.Column('worked_ms', sa.BigInteger(), server_default='0', nullable=False))
        batch_op.add_column(sa.Column('resumed_at', UTCDateTime(), nullable=True))
    op.create_table(
        'approvals',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('execution_id', sa.Integer(), nullable=False),
        sa.Column('node_id', sa.String(length=64), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('mode', sa.String(length=12), nullable=False),
        sa.Column('title', sa.Text(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('approvers', sa.JSON(), nullable=False),
        sa.Column('comment_on', sa.Boolean(), nullable=False),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('valid_until', UTCDateTime(), nullable=True),
        sa.Column('remind_at', UTCDateTime(), nullable=True),
        sa.Column('reminded', sa.Boolean(), nullable=False),
        sa.Column('state', sa.String(length=12), nullable=False),
        sa.Column('answer', sa.String(length=12), nullable=True),
        sa.Column('answered_by', sa.Text(), nullable=True),
        sa.Column('answered_at', UTCDateTime(), nullable=True),
        sa.Column('comment', sa.Text(), nullable=True),
        sa.Column('wake_reason', sa.String(length=12), nullable=True),
        sa.Column('snapshot', sa.LargeBinary(), nullable=True),
        sa.ForeignKeyConstraint(['execution_id'], ['executions.id'], name=op.f('fk_approvals_execution_id_executions'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_approvals')),
        sa.UniqueConstraint('token_hash', name=op.f('uq_approvals_token_hash')),
    )
    op.create_index(op.f('ix_approvals_execution_id'), 'approvals', ['execution_id'])
    op.create_index('ix_approvals_state_valid_until', 'approvals', ['state', 'valid_until'])
    op.create_index('ix_approvals_state_remind_at', 'approvals', ['state', 'remind_at'])


def downgrade() -> None:
    op.drop_table('approvals')
    with op.batch_alter_table('executions') as batch_op:
        batch_op.drop_column('resumed_at')
        batch_op.drop_column('worked_ms')
