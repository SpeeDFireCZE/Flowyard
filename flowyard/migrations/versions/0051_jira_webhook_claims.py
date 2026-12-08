# SPDX-License-Identifier: AGPL-3.0-or-later
"""Jira's webhooks: one row a step, claimed by one server, with a signing secret of its own

The review of plans 69-73: a reconcile claims a row before it calls Jira (two servers never register a webhook twice),
a row is unique for its step and environment, and Jira Cloud signs with a secret of the registration's own (no longer
the token of the address, which logs and Jira's settings show), required once a signed call came.

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-08 23:30:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0051'
down_revision = '0050'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # a step's second row (an earlier reconcile's), its older ones dropped: what they registered is found by its address
    op.execute("DELETE FROM jira_webhooks WHERE workflow_id IS NOT NULL AND id NOT IN (SELECT MAX(id) FROM jira_webhooks"
               " WHERE workflow_id IS NOT NULL GROUP BY workflow_id, node_id, environment)")
    with op.batch_alter_table('jira_webhooks') as batch:
        batch.add_column(sa.Column('claimed_until', UTCDateTime(), nullable=True))
        batch.add_column(sa.Column('signing_secret', sa.Text(), nullable=True))
        batch.add_column(sa.Column('signature_seen', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.create_unique_constraint('uq_jira_webhooks_workflow_id_node_id_environment',
                                       ['workflow_id', 'node_id', 'environment'])


def downgrade() -> None:
    with op.batch_alter_table('jira_webhooks') as batch:
        batch.drop_constraint('uq_jira_webhooks_workflow_id_node_id_environment', type_='unique')
        batch.drop_column('signature_seen')
        batch.drop_column('signing_secret')
        batch.drop_column('claimed_until')
