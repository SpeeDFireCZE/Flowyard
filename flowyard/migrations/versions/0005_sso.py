# SPDX-License-Identifier: AGPL-3.0-or-later
"""sign-in through LDAP and OpenID Connect

The OpenID Connect providers; a user may wait to be linked through one of them (link_provider_id,
SET NULL when the provider goes); one account per (auth_source, external_id); a group membership
says who made it (source), and the existing ones were made by hand. The LDAP settings and the
switch of local sign-in are rows of settings, which need no change of the schema.

By hand, as in 0004: the provider's name sorts by code point on PostgreSQL too (collation "C").
On SQLite users gets one batch rebuild (its foreign key and unique constraint need one); the new
column of group_members has a server default, so the existing rows get "manual" without one.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-27 09:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def _code_point_string(length: int) -> sa.types.TypeEngine:
    return sa.String(length=length).with_variant(sa.String(length=length, collation='C'), 'postgresql')


def upgrade() -> None:
    op.create_table('oidc_providers',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', _code_point_string(100), nullable=False),
    sa.Column('issuer', sa.String(length=500), nullable=False),
    sa.Column('client_id', sa.String(length=255), nullable=False),
    sa.Column('client_secret', sa.Text(), nullable=True),
    sa.Column('scopes', sa.String(length=500), nullable=False),
    sa.Column('groups_claim', sa.String(length=200), nullable=False),
    sa.Column('allowed_domains', sa.JSON(), nullable=False),
    sa.Column('required_groups', sa.JSON(), nullable=False),
    sa.Column('mappings', sa.JSON(), nullable=False),
    sa.Column('trust_email_without_verified', sa.Boolean(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_oidc_providers')),
    sa.UniqueConstraint('issuer', name=op.f('uq_oidc_providers_issuer'))
    )
    # On SQLite a batch rebuild of users; safe for its child rows, see migrations/env.py.
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('link_provider_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(op.f('fk_users_link_provider_id_oidc_providers'), 'oidc_providers',
                                    ['link_provider_id'], ['id'], ondelete='SET NULL')
        batch_op.create_index(op.f('ix_users_link_provider_id'), ['link_provider_id'], unique=False)
        batch_op.create_unique_constraint('uq_users_auth_source_external_id', ['auth_source', 'external_id'])
    # A plain ALTER TABLE ADD COLUMN on SQLite too (a constant default, no constraint).
    with op.batch_alter_table('group_members', schema=None) as batch_op:
        batch_op.add_column(sa.Column('source', sa.String(length=40), server_default='manual', nullable=False))


def downgrade() -> None:
    with op.batch_alter_table('group_members', schema=None) as batch_op:
        batch_op.drop_column('source')
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_constraint('uq_users_auth_source_external_id', type_='unique')
        batch_op.drop_index(op.f('ix_users_link_provider_id'))
        batch_op.drop_constraint(op.f('fk_users_link_provider_id_oidc_providers'), type_='foreignkey')
        batch_op.drop_column('link_provider_id')
    op.drop_table('oidc_providers')
