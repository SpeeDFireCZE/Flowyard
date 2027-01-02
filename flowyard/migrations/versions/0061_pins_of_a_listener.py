# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the run of a test call takes from the editor's pins (plan 99): webhook_tests.reused, as executions.reused has it; the pins of the
page that listens, not those of the server as the call comes.

Revision ID: 0061
Revises: 0060
Create Date: 2027-01-01 15:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0061'
down_revision = '0060'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("webhook_tests") as batch:
        batch.add_column(sa.Column("reused", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("webhook_tests") as batch:
        batch.drop_column("reused")
