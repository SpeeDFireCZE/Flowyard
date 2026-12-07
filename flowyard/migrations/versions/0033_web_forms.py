# SPDX-License-Identifier: AGPL-3.0-or-later
"""web forms

Spec 2026-11-30-flowyard-web-forms-design.md (plan 29): a form's path is held beside a webhook's, unique per kind
(webhook_paths.kind, webhook_tests.kind); a form sent waits on a page of its own (form_sends); the name and password
a form asks for (form_logins).

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-04 01:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0033'
down_revision = '0032'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('webhook_paths') as batch:
        batch.add_column(sa.Column('kind', sa.String(length=12), nullable=False, server_default='webhook'))
        batch.drop_constraint('uq_webhook_paths_environment_path', type_='unique')
        batch.create_unique_constraint('uq_webhook_paths_environment_kind_path', ['environment', 'kind', 'path'])
    with op.batch_alter_table('webhook_tests') as batch:
        batch.add_column(sa.Column('kind', sa.String(length=12), nullable=False, server_default='webhook'))
        batch.drop_constraint('uq_webhook_tests_path', type_='unique')
        batch.create_unique_constraint('uq_webhook_tests_kind_path', ['kind', 'path'])
    op.create_table(
        'form_sends',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('workflow_id', sa.Integer(), nullable=False),
        sa.Column('node_id', sa.String(length=64), nullable=False),
        sa.Column('environment', sa.String(length=12), nullable=False),
        sa.Column('path', sa.String(length=200), nullable=False),
        sa.Column('execution_id', sa.Integer(), nullable=True),
        sa.Column('browser', sa.String(length=64), nullable=False),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_form_sends_workflow_id_workflows'),
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['execution_id'], ['executions.id'], name=op.f('fk_form_sends_execution_id_executions'),
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_form_sends')),
    )
    op.create_index(op.f('ix_form_sends_workflow_id'), 'form_sends', ['workflow_id'], unique=False)
    op.create_index(op.f('ix_form_sends_created_at'), 'form_sends', ['created_at'], unique=False)
    op.create_table(
        'form_logins',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('workflow_id', sa.Integer(), nullable=False),
        sa.Column('node_id', sa.String(length=64), nullable=False),
        sa.Column('username', sa.String(length=200), nullable=False),
        sa.Column('password_hash', sa.Text(), nullable=False),
        sa.Column('updated_at', UTCDateTime(), nullable=False),
        sa.Column('updated_by', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_form_logins_workflow_id_workflows'),
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['updated_by'], ['users.id'], name=op.f('fk_form_logins_updated_by_users'),
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_form_logins')),
        sa.UniqueConstraint('workflow_id', 'node_id', name='uq_form_logins_workflow_id_node_id'),
    )


def downgrade() -> None:
    op.drop_table('form_logins')
    op.drop_index(op.f('ix_form_sends_created_at'), table_name='form_sends')
    op.drop_index(op.f('ix_form_sends_workflow_id'), table_name='form_sends')
    op.drop_table('form_sends')
    op.execute("DELETE FROM webhook_tests WHERE kind <> 'webhook'")
    op.execute("DELETE FROM webhook_paths WHERE kind <> 'webhook'")
    with op.batch_alter_table('webhook_tests') as batch:
        batch.drop_constraint('uq_webhook_tests_kind_path', type_='unique')
        batch.create_unique_constraint('uq_webhook_tests_path', ['path'])
        batch.drop_column('kind')
    with op.batch_alter_table('webhook_paths') as batch:
        batch.drop_constraint('uq_webhook_paths_environment_kind_path', type_='unique')
        batch.create_unique_constraint('uq_webhook_paths_environment_path', ['environment', 'path'])
        batch.drop_column('kind')
