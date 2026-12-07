# SPDX-License-Identifier: AGPL-3.0-or-later
"""connections to Infisical and Vault

Spec 2026-11-29-flowyard-secret-stores-design.md (plan 24, Task 2): secret_stores keeps each connection an
instance admin made: its settings, and how Flowyard signs in there (encrypted).

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-29 13:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0024'
down_revision = '0023'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('secret_stores',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('settings', sa.JSON(), nullable=False),
    sa.Column('secret', sa.Text(), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', UTCDateTime(), nullable=False),
    sa.Column('updated_at', UTCDateTime(), nullable=False),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_secret_stores_created_by_users'),
                            ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_secret_stores')),
    sa.UniqueConstraint('name', name='uq_secret_stores_name')
    )


def downgrade() -> None:
    op.drop_table('secret_stores')
