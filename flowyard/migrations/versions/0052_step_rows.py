# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps whose fixed boxes became rows

Plan 66 (the owner, 8. 12.): Sort, Summarize, Switch and the SQL steps take rows (type_version 2); the stored
workflow versions, drafts and test listens are converted (flowyard.step_versions); a run's copy is converted when it
is read. Going back leaves them in version 2: an older Flowyard refuses such a step as one it does not know.

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-08 23:59:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard import step_versions

revision = '0052'
down_revision = '0051'
branch_labels = None
depends_on = None

TABLES = ("workflow_versions", "workflow_drafts", "webhook_tests")


def upgrade() -> None:
    bind = op.get_bind()
    for name in TABLES:
        table = sa.table(name, sa.column("id", sa.Integer), sa.column("definition", sa.JSON))
        for row_id, definition in bind.execute(sa.select(table.c.id, table.c.definition)).all():
            converted = step_versions.upgrade(definition)
            if converted is not definition:
                bind.execute(table.update().where(table.c.id == row_id).values(definition=converted))


def downgrade() -> None:
    pass  # version 2 stays: nothing of it can be put back into three fixed boxes without loss
