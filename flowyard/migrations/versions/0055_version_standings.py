# SPDX-License-Identifier: AGPL-3.0-or-later
"""A version keeps its deleted author's role in the project

Plan 82 (the owner, 13. 12. 2026): a run of a version whose author was deleted acts for the workflow's project in the
role the account had there (flowyard/authors.py); users_admin.delete writes it, a row beside the version. The
versions of authors deleted before stay without one: they act for nobody, as they did, and their workflows say so.

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-13 10:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0055'
down_revision = '0054'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workflow_version_standings",
        sa.Column("version_id", sa.Integer, sa.ForeignKey("workflow_versions.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("role", sa.String(10), nullable=False))


def downgrade() -> None:
    op.drop_table("workflow_version_standings")
