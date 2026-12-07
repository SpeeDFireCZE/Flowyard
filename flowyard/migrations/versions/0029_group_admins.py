# SPDX-License-Identifier: AGPL-3.0-or-later
"""group admins

Spec 2026-12-03-flowyard-members-projects-group-admins-design.md (plan 28d): a member of a group may be its group
admin (group_members.is_admin), who adds and removes people in it.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-03 18:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0029'
down_revision = '0028'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('group_members', sa.Column('is_admin', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table('group_members') as batch:
        batch.drop_column('is_admin')
