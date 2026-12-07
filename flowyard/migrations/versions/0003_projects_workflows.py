# SPDX-License-Identifier: AGPL-3.0-or-later
"""projects and workflows

Projects (every user's personal one and team projects) with their members, workflows with
their versions, and tags. Every existing user gets a personal project (grey, no name of its
own), as every new account does from now on (flowyard.projects.ensure_personal_project).

Two things models/__init__ cannot show and autogenerate does not compare, written by hand:
the unique indexes of projects are partial (WHERE kind = ...) on both databases, and the names
and their folded keys sort by code point on PostgreSQL too (collation "C", see
models.base.code_point_string).

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-26 18:00:00.000000
"""
from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None

# The two foreign keys from workflows to workflow_versions: the tables refer to each other, so
# these come after both tables.
VERSION_FOREIGN_KEYS = ('uat_version_id', 'production_version_id')


def _code_point_string(length: int) -> sa.types.TypeEngine:
    return sa.String(length=length).with_variant(sa.String(length=length, collation='C'), 'postgresql')


def _create_projects() -> None:
    op.create_table('projects',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('owner_user_id', sa.Integer(), nullable=True),
    sa.Column('name', _code_point_string(100), nullable=False),
    sa.Column('name_key', _code_point_string(400), nullable=False),
    sa.Column('color', sa.String(length=20), nullable=False),
    sa.Column('description', sa.String(length=500), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("kind IN ('personal', 'team')", name=op.f('ck_projects_kind')),
    sa.ForeignKeyConstraint(['owner_user_id'], ['users.id'], name=op.f('fk_projects_owner_user_id_users'),
                            ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_projects'))
    )
    for name, column, kind in (('uq_projects_team_name_key', 'name_key', 'team'),
                               ('uq_projects_personal_owner_user_id', 'owner_user_id', 'personal')):
        where = sa.text(f"kind = '{kind}'")
        op.create_index(name, 'projects', [column], unique=True, sqlite_where=where, postgresql_where=where)

    op.create_table('project_members',
    sa.Column('project_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('role', sa.String(length=20), nullable=False),
    sa.Column('added_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_project_members_project_id_projects'),
                            ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_project_members_user_id_users'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('project_id', 'user_id', name=op.f('pk_project_members'))
    )
    op.create_index(op.f('ix_project_members_user_id'), 'project_members', ['user_id'], unique=False)


def _create_workflows() -> None:
    op.create_table('tags',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', _code_point_string(50), nullable=False),
    sa.Column('name_key', _code_point_string(200), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_tags')),
    sa.UniqueConstraint('name_key', name=op.f('uq_tags_name_key'))
    )
    op.create_table('workflows',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('project_id', sa.Integer(), nullable=False),
    sa.Column('name', _code_point_string(200), nullable=False),
    sa.Column('name_key', _code_point_string(800), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('uat_version_id', sa.Integer(), nullable=True),
    sa.Column('production_version_id', sa.Integer(), nullable=True),
    sa.Column('uat_active', sa.Boolean(), nullable=False),
    sa.Column('production_active', sa.Boolean(), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('updated_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_workflows_project_id_projects'),
                            ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_workflows_created_by_users'),
                            ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['updated_by'], ['users.id'], name=op.f('fk_workflows_updated_by_users'),
                            ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_workflows'))
    )
    op.create_index(op.f('ix_workflows_project_id'), 'workflows', ['project_id'], unique=False)
    op.create_table('workflow_versions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('number', sa.Integer(), nullable=False),
    sa.Column('definition', sa.JSON(), nullable=False),
    sa.Column('saved_by', sa.Integer(), nullable=True),
    sa.Column('saved_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_workflow_versions_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['saved_by'], ['users.id'], name=op.f('fk_workflow_versions_saved_by_users'),
                            ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_workflow_versions')),
    sa.UniqueConstraint('workflow_id', 'number', name=op.f('uq_workflow_versions_workflow_id_number'))
    )
    # On SQLite a batch rebuild of the new, empty workflows table.
    with op.batch_alter_table('workflows', schema=None) as batch_op:
        for column in VERSION_FOREIGN_KEYS:
            batch_op.create_foreign_key(batch_op.f(f'fk_workflows_{column}_workflow_versions'), 'workflow_versions',
                                        [column], ['id'])
    op.create_table('workflow_tags',
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('tag_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['tag_id'], ['tags.id'], name=op.f('fk_workflow_tags_tag_id_tags'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_workflow_tags_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('workflow_id', 'tag_id', name=op.f('pk_workflow_tags'))
    )
    op.create_index(op.f('ix_workflow_tags_tag_id'), 'workflow_tags', ['tag_id'], unique=False)


def _personal_project_for_every_user() -> None:
    users = sa.table('users', sa.column('id', sa.Integer()))
    stamp = sa.DateTime(timezone=True)
    projects = sa.table('projects', sa.column('kind'), sa.column('owner_user_id'), sa.column('name'),
                        sa.column('name_key'), sa.column('color'), sa.column('description'),
                        sa.column('created_at', stamp), sa.column('updated_at', stamp))
    now = datetime.now(UTC)
    rows = sa.select(sa.literal('personal'), users.c.id, sa.literal(''), sa.literal(''), sa.literal('grey'),
                     sa.literal(''), sa.literal(now, stamp), sa.literal(now, stamp)).order_by(users.c.id)
    op.execute(projects.insert().from_select(
        ['kind', 'owner_user_id', 'name', 'name_key', 'color', 'description', 'created_at', 'updated_at'], rows))


def upgrade() -> None:
    _create_projects()
    _create_workflows()
    _personal_project_for_every_user()


def downgrade() -> None:
    op.drop_index(op.f('ix_workflow_tags_tag_id'), table_name='workflow_tags')
    op.drop_table('workflow_tags')
    # workflows and workflow_versions refer to each other: one side's constraints go first.
    with op.batch_alter_table('workflows', schema=None) as batch_op:
        for column in VERSION_FOREIGN_KEYS:
            batch_op.drop_constraint(batch_op.f(f'fk_workflows_{column}_workflow_versions'), type_='foreignkey')
    op.drop_table('workflow_versions')
    op.drop_index(op.f('ix_workflows_project_id'), table_name='workflows')
    op.drop_table('workflows')
    op.drop_table('tags')
    op.drop_index(op.f('ix_project_members_user_id'), table_name='project_members')
    op.drop_table('project_members')
    op.drop_index('uq_projects_personal_owner_user_id', table_name='projects')
    op.drop_index('uq_projects_team_name_key', table_name='projects')
    op.drop_table('projects')
