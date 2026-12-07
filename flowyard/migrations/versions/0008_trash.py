# SPDX-License-Identifier: AGPL-3.0-or-later
"""a trash for deleted workflows and projects

A deleted workflow or team project stays, with when and by whom it was deleted (design of the
trash, T1), until the admins of the instance restore it or it is deleted for good. The
name of a team project is unique among the live ones only, so a name in the trash is free.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-27 14:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None

TEAM = "kind = 'team'"
LIVE_TEAM = "kind = 'team' AND deleted_at IS NULL"


def _columns(table: str) -> None:
    # On SQLite a batch rebuild of the table; safe for its child rows, see migrations/env.py.
    with op.batch_alter_table(table, schema=None) as batch_op:
        batch_op.add_column(sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('deleted_by', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(op.f(f'fk_{table}_deleted_by_users'), 'users', ['deleted_by'], ['id'],
                                    ondelete='SET NULL')
        batch_op.create_index(op.f(f'ix_{table}_deleted_at'), ['deleted_at'], unique=False)


def upgrade() -> None:
    _columns('workflows')
    _columns('projects')
    op.drop_index('uq_projects_team_name_key', table_name='projects')
    op.create_index('uq_projects_team_name_key', 'projects', ['name_key'], unique=True,
                    sqlite_where=sa.text(LIVE_TEAM), postgresql_where=sa.text(LIVE_TEAM))


TRASHED_WORKFLOWS = "SELECT id FROM workflows WHERE deleted_at IS NOT NULL"
TRASHED_PROJECTS = ("SELECT id FROM projects WHERE deleted_at IS NOT NULL AND NOT EXISTS "
                    "(SELECT 1 FROM workflows WHERE workflows.project_id = projects.id AND workflows.deleted_at IS NULL)")


def downgrade() -> None:
    # What is in the trash goes for good: without the columns it would come back as if never deleted.
    # The rows that refer to it go first, by hand: on SQLite the foreign keys are off while a step
    # runs (migrations/env.py), so ON DELETE CASCADE does nothing, and the check after the step
    # would find them.
    op.execute(sa.text("UPDATE workflows SET uat_version_id = NULL, production_version_id = NULL "
                       "WHERE deleted_at IS NOT NULL"))  # first: on PostgreSQL they point at the versions
    for table in ("workflow_versions", "workflow_tags", "api_key_workflows"):
        op.execute(sa.text(f"DELETE FROM {table} WHERE workflow_id IN ({TRASHED_WORKFLOWS})"))
    op.execute(sa.text("DELETE FROM workflows WHERE deleted_at IS NOT NULL"))
    for table in ("project_members", "api_key_projects"):
        op.execute(sa.text(f"DELETE FROM {table} WHERE project_id IN ({TRASHED_PROJECTS})"))
    op.execute(sa.text(f"DELETE FROM projects WHERE id IN ({TRASHED_PROJECTS})"))
    op.drop_index('uq_projects_team_name_key', table_name='projects')
    op.create_index('uq_projects_team_name_key', 'projects', ['name_key'], unique=True,
                    sqlite_where=sa.text(TEAM), postgresql_where=sa.text(TEAM))
    for table in ('projects', 'workflows'):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_index(op.f(f'ix_{table}_deleted_at'))
            batch_op.drop_constraint(op.f(f'fk_{table}_deleted_by_users'), type_='foreignkey')
            batch_op.drop_column('deleted_by')
            batch_op.drop_column('deleted_at')
