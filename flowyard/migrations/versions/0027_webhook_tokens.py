# SPDX-License-Identifier: AGPL-3.0-or-later
"""the tokens of Webhook steps that require one

Spec 2026-11-30-flowyard-run-environments-folders-webhook-tokens-design.md (plan 28, Task 3): webhook_tokens
keeps a production and a UAT token a Webhook step, encrypted with the instance's key, outside the definition.

Revision ID: 0027
Revises: 0026
Create Date: 2026-11-30 18:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0027'
down_revision = '0026'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('webhook_tokens',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('node_id', sa.String(length=64), nullable=False),
    sa.Column('environment', sa.String(length=16), nullable=False),
    sa.Column('token_encrypted', sa.Text(), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', UTCDateTime(), nullable=False),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_webhook_tokens_created_by_users'),
                            ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_webhook_tokens_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_webhook_tokens')),
    sa.UniqueConstraint('workflow_id', 'node_id', 'environment', name='uq_webhook_tokens_workflow_id_node_id_environment')
    )


def downgrade() -> None:
    op.drop_table('webhook_tokens')
