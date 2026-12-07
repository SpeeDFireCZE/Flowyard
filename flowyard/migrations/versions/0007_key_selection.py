# SPDX-License-Identifier: AGPL-3.0-or-later
"""API keys limited to chosen projects and workflows

The projects and workflows a key was limited to (design of the key selection, K6), and whether it
was limited at all: a limited key whose choices were all deleted reads nothing, while a key that
was never limited reads whatever its rights allow. The rows go with their key, project or workflow.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-27 13:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('api_key_projects',
    sa.Column('key_id', sa.Integer(), nullable=False),
    sa.Column('project_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['key_id'], ['api_keys.id'], name=op.f('fk_api_key_projects_key_id_api_keys'),
                            ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_api_key_projects_project_id_projects'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('key_id', 'project_id', name=op.f('pk_api_key_projects'))
    )
    op.create_index(op.f('ix_api_key_projects_project_id'), 'api_key_projects', ['project_id'], unique=False)
    op.create_table('api_key_workflows',
    sa.Column('key_id', sa.Integer(), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['key_id'], ['api_keys.id'], name=op.f('fk_api_key_workflows_key_id_api_keys'),
                            ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_api_key_workflows_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('key_id', 'workflow_id', name=op.f('pk_api_key_workflows'))
    )
    op.create_index(op.f('ix_api_key_workflows_workflow_id'), 'api_key_workflows', ['workflow_id'], unique=False)
    # A plain ALTER TABLE ADD COLUMN on SQLite too (a constant default, no constraint).
    with op.batch_alter_table('api_keys', schema=None) as batch_op:
        batch_op.add_column(sa.Column('limited', sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    with op.batch_alter_table('api_keys', schema=None) as batch_op:
        batch_op.drop_column('limited')
    op.drop_index(op.f('ix_api_key_workflows_workflow_id'), table_name='api_key_workflows')
    op.drop_table('api_key_workflows')
    op.drop_index(op.f('ix_api_key_projects_project_id'), table_name='api_key_projects')
    op.drop_table('api_key_projects')
