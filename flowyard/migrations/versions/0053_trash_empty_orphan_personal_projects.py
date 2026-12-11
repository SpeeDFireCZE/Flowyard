# SPDX-License-Identifier: AGPL-3.0-or-later
"""The empty personal projects of deleted users go to the trash

The owner, 11. 12. 2026: a deleted user's personal project stayed under All projects → Personal for good, with no
workflow in it, and a personal project cannot be deleted. From now the deletion of a user trashes an empty one
(projects.trash_if_left_empty); this trashes those left before, as an empty team project is trashed. One that holds a
live workflow stays, for it to be moved. Going back leaves them in the trash (they can be restored there).

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-11 12:00:00.000000
"""
from __future__ import annotations

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = '0053'
down_revision = '0052'
branch_labels = None
depends_on = None


def upgrade() -> None:
    projects = sa.table("projects", sa.column("id", sa.Integer), sa.column("kind", sa.String),
                        sa.column("owner_user_id", sa.Integer), sa.column("deleted_at", sa.DateTime(timezone=True)),
                        sa.column("deleted_by", sa.Integer))
    workflows = sa.table("workflows", sa.column("project_id", sa.Integer),
                         sa.column("deleted_at", sa.DateTime(timezone=True)))
    live = sa.exists().where(workflows.c.project_id == projects.c.id, workflows.c.deleted_at.is_(None))
    op.get_bind().execute(sa.update(projects).where(
        projects.c.kind == "personal", projects.c.owner_user_id.is_(None), projects.c.deleted_at.is_(None), ~live)
        .values(deleted_at=datetime.now(timezone.utc), deleted_by=None))


def downgrade() -> None:
    pass  # they stay in the trash, where they can be restored
