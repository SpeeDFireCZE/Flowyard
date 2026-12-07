# SPDX-License-Identifier: AGPL-3.0-or-later
"""credentials and their grants

Spec 2026-11-29-flowyard-credentials-design.md (plan 21, Task 1): credentials (a name and a type in a
project, production and UAT values encrypted, the hosts each may go to, the UAT exception) and
credential_members (shared to use without seeing, or to manage).

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-29 18:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime, code_point_string

revision = '0020'
down_revision = '0019'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'credentials',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('name_key', code_point_string(400), nullable=False),
        sa.Column('type', sa.String(length=32), nullable=False),
        sa.Column('production_values', sa.Text(), nullable=True),
        sa.Column('uat_values', sa.Text(), nullable=True),
        sa.Column('production_hosts', sa.Text(), nullable=False),
        sa.Column('uat_hosts', sa.Text(), nullable=False),
        sa.Column('uat_uses_production', sa.Boolean(), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('updated_at', UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name='fk_credentials_project_id_projects',
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], name='fk_credentials_created_by_users', ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name='pk_credentials'),
        sa.UniqueConstraint('project_id', 'name_key', name='uq_credentials_project_id_name_key'),
        sqlite_autoincrement=True,
    )
    op.create_index('ix_credentials_project_id', 'credentials', ['project_id'], unique=False)
    op.create_table(
        'credential_members',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('credential_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('group_id', sa.Integer(), nullable=True),
        sa.Column('role', sa.String(length=20), nullable=False),
        sa.Column('added_by', sa.Integer(), nullable=True),
        sa.Column('added_at', UTCDateTime(), nullable=False),
        sa.CheckConstraint('(user_id IS NOT NULL AND group_id IS NULL) OR (user_id IS NULL AND group_id IS NOT NULL)',
                           name='ck_credential_members_user_or_group'),
        sa.ForeignKeyConstraint(['credential_id'], ['credentials.id'],
                                name='fk_credential_members_credential_id_credentials', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name='fk_credential_members_user_id_users', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['group_id'], ['groups.id'], name='fk_credential_members_group_id_groups',
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['added_by'], ['users.id'], name='fk_credential_members_added_by_users',
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name='pk_credential_members'),
        sa.UniqueConstraint('credential_id', 'user_id', name='uq_credential_members_credential_id_user_id'),
        sa.UniqueConstraint('credential_id', 'group_id', name='uq_credential_members_credential_id_group_id'),
    )
    op.create_index('ix_credential_members_credential_id', 'credential_members', ['credential_id'], unique=False)
    op.create_index('ix_credential_members_user_id', 'credential_members', ['user_id'], unique=False)
    op.create_index('ix_credential_members_group_id', 'credential_members', ['group_id'], unique=False)


def downgrade() -> None:
    op.drop_table('credential_members')
    op.drop_table('credentials')
