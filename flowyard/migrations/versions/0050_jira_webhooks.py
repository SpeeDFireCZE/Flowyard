# SPDX-License-Identifier: AGPL-3.0-or-later
"""The webhooks Flowyard registers in Jira

Plan 70 (the owner, 8. 12.): a Jira: event step's webhook is registered in Jira by Flowyard and removed when its
environment is switched off or the step changes or goes; a row a webhook, kept until Jira has removed it.

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-08 22:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0050'
down_revision = '0049'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'jira_webhooks',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('workflow_id', sa.Integer(), nullable=True),
        sa.Column('node_id', sa.String(length=64), nullable=False),
        sa.Column('environment', sa.String(length=12), nullable=False),
        sa.Column('credential_id', sa.Integer(), nullable=True),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('jira_id', sa.String(length=64), nullable=True),
        sa.Column('signed', sa.Boolean(), nullable=False),
        sa.Column('fingerprint', sa.String(length=64), nullable=False),
        sa.Column('state', sa.String(length=12), nullable=False),
        sa.Column('problem', sa.JSON(), nullable=True),
        sa.Column('updated_at', UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_jira_webhooks_workflow_id_workflows'),
                                ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['credential_id'], ['credentials.id'],
                                name=op.f('fk_jira_webhooks_credential_id_credentials'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_jira_webhooks_user_id_users'),
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_jira_webhooks')),
    )
    with op.batch_alter_table('jira_webhooks') as batch:
        batch.create_index(batch.f('ix_jira_webhooks_workflow_id'), ['workflow_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('jira_webhooks') as batch:
        batch.drop_index(batch.f('ix_jira_webhooks_workflow_id'))
    op.drop_table('jira_webhooks')
