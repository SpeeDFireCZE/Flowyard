# SPDX-License-Identifier: AGPL-3.0-or-later
"""webhook_tests: who listens for a call of a webhook's test address

Spec 2026-11-29-flowyard-webhook-addresses-design.md (plan 18, Task 1).

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-29 00:30:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0016'
down_revision = '0015'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('webhook_tests',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('node_id', sa.String(length=64), nullable=False),
    sa.Column('path', sa.String(length=200), nullable=False),
    sa.Column('method', sa.String(length=10), nullable=False),
    sa.Column('definition', sa.JSON(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('execution_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_webhook_tests_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_webhook_tests_user_id_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['execution_id'], ['executions.id'], name=op.f('fk_webhook_tests_execution_id_executions'),
                            ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_webhook_tests')),
    sa.UniqueConstraint('workflow_id', name=op.f('uq_webhook_tests_workflow_id')),
    sa.UniqueConstraint('path', name=op.f('uq_webhook_tests_path'))
    )


def downgrade() -> None:
    op.drop_table('webhook_tests')
