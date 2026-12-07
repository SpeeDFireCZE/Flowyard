# SPDX-License-Identifier: AGPL-3.0-or-later
"""keys of projects and workflows, a credential of one workflow

Spec 2026-11-29-flowyard-secret-stores-design.md (plan 24, Task 1): secret_keys keeps the key a secret in a
vault names a project or a workflow by; a credential may belong to one workflow of its project (NULL: the
whole project, as every credential made before).

Revision ID: 0023
Revises: 0022
Create Date: 2026-11-29 12:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0023'
down_revision = '0022'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('secret_keys',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('project_id', sa.Integer(), nullable=True),
    sa.Column('workflow_id', sa.Integer(), nullable=True),
    sa.Column('key', sa.String(length=16), nullable=False),
    sa.CheckConstraint('(project_id IS NOT NULL AND workflow_id IS NULL) OR (project_id IS NULL AND workflow_id IS NOT NULL)',
                       name=op.f('ck_secret_keys_project_or_workflow')),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_secret_keys_project_id_projects'),
                            ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_secret_keys_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_secret_keys')),
    sa.UniqueConstraint('key', name='uq_secret_keys_key'),
    sa.UniqueConstraint('project_id', name='uq_secret_keys_project_id'),
    sa.UniqueConstraint('workflow_id', name='uq_secret_keys_workflow_id')
    )
    with op.batch_alter_table('credentials', table_kwargs={'sqlite_autoincrement': True}) as batch:
        batch.add_column(sa.Column('workflow_id', sa.Integer(), nullable=True))
        batch.create_foreign_key(op.f('fk_credentials_workflow_id_workflows'), 'workflows', ['workflow_id'], ['id'],
                                 ondelete='CASCADE')
        batch.create_index(op.f('ix_credentials_workflow_id'), ['workflow_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('credentials', table_kwargs={'sqlite_autoincrement': True}) as batch:
        batch.drop_index(op.f('ix_credentials_workflow_id'))
        batch.drop_constraint(op.f('fk_credentials_workflow_id_workflows'), type_='foreignkey')
        batch.drop_column('workflow_id')
    op.drop_table('secret_keys')
