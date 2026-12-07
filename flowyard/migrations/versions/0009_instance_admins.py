# SPDX-License-Identifier: AGPL-3.0-or-later
"""the instance knows only admins and members

An owner of the instance becomes an admin (design of roles and workflow permissions, W1): the
word "owner" stays for projects and workflows. Every admin may do what the owner did, and the
instance keeps an active local admin with a password. Data only, no column changes.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-27 18:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text("UPDATE users SET instance_role = 'admin' WHERE instance_role = 'owner'"))


def downgrade() -> None:
    # Who was the owner before is not kept: the oldest active local admin with a password becomes it,
    # so the older version finds the owner it needs.
    op.execute(sa.text(
        "UPDATE users SET instance_role = 'owner' WHERE id = (SELECT MIN(id) FROM users WHERE instance_role = 'admin' "
        "AND disabled = :no AND auth_source = 'local' AND password_hash IS NOT NULL)").bindparams(
        sa.bindparam("no", False, type_=sa.Boolean())))
