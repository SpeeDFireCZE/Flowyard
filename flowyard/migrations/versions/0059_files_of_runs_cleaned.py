# SPDX-License-Identifier: AGPL-3.0-or-later
"""The files of runs are cleaned (plan 90)

- run_files: when a file came (the ones there: when their run did), when somebody last worked with it, when it was deleted.
- workflows: how many hours the files of its runs stay once a run ended; none: as long as the run.

Revision ID: 0059
Revises: 0058
Create Date: 2026-12-27 22:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0059'
down_revision = '0058'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("run_files") as batch:
        for name in ("created_at", "last_used_at", "deleted_at"):
            batch.add_column(sa.Column(name, UTCDateTime(), nullable=True))
    op.execute("UPDATE run_files SET created_at = (SELECT queued_at FROM executions WHERE executions.id = run_files.execution_id)")
    with op.batch_alter_table("run_files") as batch:
        batch.alter_column("created_at", existing_type=UTCDateTime(), nullable=False)
    with op.batch_alter_table("workflows") as batch:
        batch.add_column(sa.Column("files_kept_hours", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("workflows") as batch:
        batch.drop_column("files_kept_hours")
    with op.batch_alter_table("run_files") as batch:
        for name in ("deleted_at", "last_used_at", "created_at"):
            batch.drop_column(name)
