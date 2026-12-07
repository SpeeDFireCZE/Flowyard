# SPDX-License-Identifier: AGPL-3.0-or-later
"""a credential kept in a vault

Spec 2026-11-29-flowyard-secret-stores-design.md (plan 24, Task 3): a credential's values may be kept in a
connection to Infisical or Vault (store_id), refs naming the secret of each field there.

Revision ID: 0025
Revises: 0024
Create Date: 2026-11-29 14:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0025'
down_revision = '0024'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('credentials', table_kwargs={'sqlite_autoincrement': True}) as batch:
        batch.add_column(sa.Column('store_id', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('refs', sa.JSON(), nullable=True))
        batch.create_foreign_key(op.f('fk_credentials_store_id_secret_stores'), 'secret_stores', ['store_id'], ['id'],
                                 ondelete='RESTRICT')
        batch.create_index(op.f('ix_credentials_store_id'), ['store_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('credentials', table_kwargs={'sqlite_autoincrement': True}) as batch:
        batch.drop_index(op.f('ix_credentials_store_id'))
        batch.drop_constraint(op.f('fk_credentials_store_id_secret_stores'), type_='foreignkey')
        batch.drop_column('refs')
        batch.drop_column('store_id')
