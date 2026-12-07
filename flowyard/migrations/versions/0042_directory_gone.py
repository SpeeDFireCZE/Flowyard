# SPDX-License-Identifier: AGPL-3.0-or-later
"""An LDAP account gone from the directory

Plan 47: directory_gone, the accounts the daily check disabled because the directory no longer has them.

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-05 04:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0042'
down_revision = '0041'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'directory_gone',
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('found_at', UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_directory_gone_user_id_users'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id', name=op.f('pk_directory_gone')),
    )


def downgrade() -> None:
    op.drop_table('directory_gone')
