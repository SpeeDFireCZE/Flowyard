# SPDX-License-Identifier: AGPL-3.0-or-later
"""users and groups granted one workflow

A workflow takes users and groups with a role on top of the role in its project (design of roles
and workflow permissions, W3): somebody granted a workflow alone sees that workflow and nothing
else of its project.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-27 19:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None

MEMBERS_CHECK = '(user_id IS NOT NULL AND group_id IS NULL) OR (user_id IS NULL AND group_id IS NOT NULL)'


def upgrade() -> None:
    op.create_table('workflow_members',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('group_id', sa.Integer(), nullable=True),
    sa.Column('role', sa.String(length=20), nullable=False),
    sa.Column('added_by', sa.Integer(), nullable=True),
    sa.Column('added_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint(MEMBERS_CHECK, name=op.f('ck_workflow_members_user_or_group')),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_workflow_members_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_workflow_members_user_id_users'),
                            ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['group_id'], ['groups.id'], name=op.f('fk_workflow_members_group_id_groups'),
                            ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['added_by'], ['users.id'], name=op.f('fk_workflow_members_added_by_users'),
                            ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_workflow_members')),
    sa.UniqueConstraint('workflow_id', 'user_id', name='uq_workflow_members_workflow_id_user_id'),
    sa.UniqueConstraint('workflow_id', 'group_id', name='uq_workflow_members_workflow_id_group_id')
    )
    op.create_index(op.f('ix_workflow_members_user_id'), 'workflow_members', ['user_id'], unique=False)
    op.create_index(op.f('ix_workflow_members_group_id'), 'workflow_members', ['group_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_workflow_members_group_id'), table_name='workflow_members')
    op.drop_index(op.f('ix_workflow_members_user_id'), table_name='workflow_members')
    op.drop_table('workflow_members')
