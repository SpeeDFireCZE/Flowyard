# SPDX-License-Identifier: AGPL-3.0-or-later
"""an internal address of an SSO provider

The owner, 3. 12.: a provider behind a proxy in the same cluster is reached by the server through an internal
address, http allowed (oidc_providers.internal_url); the browser and the tokens keep the public issuer.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-03 23:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0030'
down_revision = '0029'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('oidc_providers', sa.Column('internal_url', sa.String(length=500), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('oidc_providers') as batch:
        batch.drop_column('internal_url')
