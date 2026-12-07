# SPDX-License-Identifier: AGPL-3.0-or-later
"""Project variables

Plan 36, Task 5: values shared by the workflows of a project, per environment, with their origin.

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-04 21:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0039'
down_revision = '0038'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'project_variables',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('name_key', sa.String(length=64), nullable=False),
        sa.Column('type', sa.String(length=12), nullable=False),
        sa.Column('production', sa.JSON(), nullable=True),
        sa.Column('uat', sa.JSON(), nullable=True),
        sa.Column('uat_same', sa.Boolean(), nullable=False),
        sa.Column('comment', sa.Text(), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_by_workflow', sa.Integer(), nullable=True),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('updated_by', sa.Integer(), nullable=True),
        sa.Column('updated_at', UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_project_variables_project_id_projects'),
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_project_variables_created_by_users'),
                                ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['created_by_workflow'], ['workflows.id'],
                                name=op.f('fk_project_variables_created_by_workflow_workflows'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['updated_by'], ['users.id'], name=op.f('fk_project_variables_updated_by_users'),
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_project_variables')),
        sa.UniqueConstraint('project_id', 'name_key', name='uq_project_variables_project_id_name_key'),
    )


def downgrade() -> None:
    op.drop_table('project_variables')
