# SPDX-License-Identifier: AGPL-3.0-or-later
"""Switch's cases with a condition each

Plan 76 (the owner, 11. 12. 2026): a case of Switch is {id, operator, value} (type_version 3); the stored workflow
versions, drafts and test listens are converted (flowyard.step_versions: version 2's cases compare by equals), as
0052 converted version 1. Going back leaves them in version 3: an older Flowyard refuses such a step.

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-11 16:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard import step_versions

revision = '0054'
down_revision = '0053'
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
    pass  # version 3 stays: a condition has no place in version 2
