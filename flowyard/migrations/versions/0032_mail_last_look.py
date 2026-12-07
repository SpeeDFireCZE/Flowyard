# SPDX-License-Identifier: AGPL-3.0-or-later
"""when a mailbox was last looked at

TODO, 3. 12.: the step Email received shows in its window its last look and its failure
(mail_states.last_look_at).

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-04 00:30:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0032'
down_revision = '0031'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('mail_states', sa.Column('last_look_at', UTCDateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('mail_states') as batch:
        batch.drop_column('last_look_at')
