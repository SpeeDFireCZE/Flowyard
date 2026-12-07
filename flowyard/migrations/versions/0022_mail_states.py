# SPDX-License-Identifier: AGPL-3.0-or-later
"""where the step Email received looks

Spec 2026-11-29-flowyard-email-trigger-design.md (plan 23, Task 4): mail_states keeps, a workflow, step and
environment, when its mailbox is looked at next and how far it was read (UIDVALIDITY and the last UID, the
account it was read on).

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-29 09:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0022'
down_revision = '0021'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('mail_states',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('node_id', sa.String(length=64), nullable=False),
    sa.Column('environment', sa.String(length=12), nullable=False),
    sa.Column('signature', sa.String(length=128), nullable=False),
    sa.Column('place', sa.String(length=128), nullable=False),
    sa.Column('account', sa.String(length=128), nullable=True),
    sa.Column('next_look_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('uid_validity', sa.BigInteger(), nullable=True),
    sa.Column('last_uid', sa.BigInteger(), nullable=True),
    sa.Column('last_problem', sa.String(length=255), nullable=True),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_mail_states_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_mail_states')),
    sa.UniqueConstraint('workflow_id', 'node_id', 'environment', name='uq_mail_states_workflow_id_node_id_environment')
    )
    op.create_index(op.f('ix_mail_states_workflow_id'), 'mail_states', ['workflow_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_mail_states_workflow_id'), table_name='mail_states')
    op.drop_table('mail_states')
