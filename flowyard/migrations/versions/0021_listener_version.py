# SPDX-License-Identifier: AGPL-3.0-or-later
"""the version a listener runs

Spec 2026-11-29-flowyard-credentials-design.md (plan 21, Task 3): one who may not edit a workflow listens
for a test call with its UAT version, never content of their own; webhook_tests.version_number keeps
which version, so the call's run acts for the version's author (credentials, calls).

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-29 20:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0021'
down_revision = '0020'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('webhook_tests') as batch:
        batch.add_column(sa.Column('version_number', sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('webhook_tests') as batch:
        batch.drop_column('version_number')
