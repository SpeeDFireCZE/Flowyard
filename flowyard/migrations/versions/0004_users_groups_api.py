# SPDX-License-Identifier: AGPL-3.0-or-later
"""users, groups and API keys

Groups with their members; a project member is now a user or a group (exactly one of them) and
has an id of its own, the order in which its rows are locked (R14). API keys, personal ones
(owned by a user, they go with the user) and service ones (owned by the instance), and the log
of the requests made with them; keys only read, so nothing records a key as the one that
changed something. Every user gets api_keys_override NULL (as their groups say), and the
existing members keep their users and roles.

By hand, as in 0003: the names sort by code point on PostgreSQL too (collation "C"), and the
checks of project_members and api_keys, which autogenerate does not compare. On PostgreSQL
the new id of project_members is a SERIAL, which numbers the existing rows and is what a new
table's integer key gets; on SQLite the batch rebuild makes it the rowid, numbered by the copy.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-26 21:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None

KEY_NAME = 60
MEMBERS_CHECK = '(user_id IS NOT NULL AND group_id IS NULL) OR (user_id IS NULL AND group_id IS NOT NULL)'
KEYS_CHECK = "(kind = 'personal' AND user_id IS NOT NULL) OR (kind = 'service' AND user_id IS NULL)"
MEMBERS_UNIQUE = (('uq_project_members_project_id_user_id', 'user_id'),
                  ('uq_project_members_project_id_group_id', 'group_id'))


def _code_point_string(length: int) -> sa.types.TypeEngine:
    return sa.String(length=length).with_variant(sa.String(length=length, collation='C'), 'postgresql')


def _create_groups() -> None:
    op.create_table('groups',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', _code_point_string(100), nullable=False),
    sa.Column('name_key', _code_point_string(400), nullable=False),
    sa.Column('description', sa.String(length=500), nullable=False),
    sa.Column('may_have_api_keys', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_groups')),
    sa.UniqueConstraint('name_key', name=op.f('uq_groups_name_key'))
    )
    op.create_table('group_members',
    sa.Column('group_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['group_id'], ['groups.id'], name=op.f('fk_group_members_group_id_groups'),
                            ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_group_members_user_id_users'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('group_id', 'user_id', name=op.f('pk_group_members'))
    )
    op.create_index(op.f('ix_group_members_user_id'), 'group_members', ['user_id'], unique=False)


def _members_through_groups() -> None:
    """project_members: its own id instead of the key (project_id, user_id), group_id next to
    user_id, exactly one of them, each once per project."""
    postgres = op.get_bind().dialect.name == 'postgresql'
    if postgres:
        op.drop_constraint(op.f('pk_project_members'), 'project_members', type_='primary')
        op.execute('ALTER TABLE project_members ADD COLUMN id SERIAL NOT NULL')
        op.create_primary_key(op.f('pk_project_members'), 'project_members', ['id'])
    with op.batch_alter_table('project_members', schema=None) as batch_op:
        if not postgres:
            batch_op.drop_constraint(op.f('pk_project_members'), type_='primary')
            batch_op.add_column(sa.Column('id', sa.Integer(), nullable=False))
            batch_op.create_primary_key(op.f('pk_project_members'), ['id'])
        batch_op.add_column(sa.Column('group_id', sa.Integer(), nullable=True))
        batch_op.alter_column('user_id', existing_type=sa.Integer(), nullable=True)
        batch_op.create_foreign_key(op.f('fk_project_members_group_id_groups'), 'groups', ['group_id'], ['id'],
                                    ondelete='CASCADE')
        batch_op.create_index(op.f('ix_project_members_group_id'), ['group_id'], unique=False)
        for name, column in MEMBERS_UNIQUE:
            batch_op.create_unique_constraint(op.f(name), ['project_id', column])
        batch_op.create_check_constraint(op.f('ck_project_members_user_or_group'), sa.text(MEMBERS_CHECK))


def _create_api_keys() -> None:
    op.create_table('api_keys',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('name', _code_point_string(KEY_NAME), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('preview', sa.String(length=16), nullable=False),
    sa.Column('scopes', sa.JSON(), nullable=False),
    sa.Column('disabled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint(KEYS_CHECK, name=op.f('ck_api_keys_kind_owner')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_api_keys_user_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_api_keys_created_by_users'),
                            ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_api_keys')),
    sa.UniqueConstraint('token_hash', name=op.f('uq_api_keys_token_hash'))
    )
    op.create_index(op.f('ix_api_keys_user_id'), 'api_keys', ['user_id'], unique=False)
    op.create_table('api_requests',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('key_id', sa.Integer(), nullable=True),
    sa.Column('key_name', sa.String(length=KEY_NAME), nullable=False),
    sa.Column('owner_id', sa.Integer(), nullable=True),
    sa.Column('method', sa.String(length=10), nullable=False),
    sa.Column('path', sa.String(length=300), nullable=False),
    sa.Column('status', sa.Integer(), nullable=False),
    sa.Column('client_ip', sa.String(length=64), nullable=True),
    sa.Column('duration_ms', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['key_id'], ['api_keys.id'], name=op.f('fk_api_requests_key_id_api_keys'),
                            ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], name=op.f('fk_api_requests_owner_id_users'),
                            ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_api_requests'))
    )
    op.create_index(op.f('ix_api_requests_at'), 'api_requests', ['at'], unique=False)
    op.create_index('ix_api_requests_key_id_at', 'api_requests', ['key_id', 'at'], unique=False)
    # Deleting a user sets its rows' owner_id to NULL; the index finds them.
    op.create_index(op.f('ix_api_requests_owner_id'), 'api_requests', ['owner_id'], unique=False)


def upgrade() -> None:
    _create_groups()
    _members_through_groups()
    _create_api_keys()
    # Nullable and without constraints: on SQLite a plain ALTER TABLE ADD COLUMN, no rebuild.
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('api_keys_override', sa.String(length=10), nullable=True))


def _members_of_users_only() -> None:
    """Back to 0003's project_members: the memberships of groups go (0003 has no groups), the
    key is (project_id, user_id) again - unique already, so the people's rows all stay."""
    op.execute('DELETE FROM project_members WHERE group_id IS NOT NULL')
    # On SQLite one batch rebuild of the child table project_members.
    with op.batch_alter_table('project_members', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('ck_project_members_user_or_group'), type_='check')
        for name, _column in MEMBERS_UNIQUE:
            batch_op.drop_constraint(op.f(name), type_='unique')
        batch_op.drop_index(op.f('ix_project_members_group_id'))
        batch_op.drop_constraint(op.f('fk_project_members_group_id_groups'), type_='foreignkey')
        batch_op.drop_column('group_id')
        batch_op.alter_column('user_id', existing_type=sa.Integer(), nullable=False)
        batch_op.drop_constraint(op.f('pk_project_members'), type_='primary')
        batch_op.drop_column('id')  # on PostgreSQL with its sequence
        batch_op.create_primary_key(op.f('pk_project_members'), ['project_id', 'user_id'])


def downgrade() -> None:
    # On SQLite a batch rebuild of users; safe for its child rows, see migrations/env.py.
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('api_keys_override')
    op.drop_index(op.f('ix_api_requests_owner_id'), table_name='api_requests')
    op.drop_index('ix_api_requests_key_id_at', table_name='api_requests')
    op.drop_index(op.f('ix_api_requests_at'), table_name='api_requests')
    op.drop_table('api_requests')
    op.drop_index(op.f('ix_api_keys_user_id'), table_name='api_keys')
    op.drop_table('api_keys')
    _members_of_users_only()
    op.drop_index(op.f('ix_group_members_user_id'), table_name='group_members')
    op.drop_table('group_members')
    op.drop_table('groups')
