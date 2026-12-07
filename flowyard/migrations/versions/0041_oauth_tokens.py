# SPDX-License-Identifier: AGPL-3.0-or-later
"""The tokens of OAuth2 credentials

Plan 45: oauth_tokens, per credential and environment, kept encrypted.

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-05 03:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0041'
down_revision = '0040'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'oauth_tokens',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('credential_id', sa.Integer(), nullable=False),
        sa.Column('environment', sa.String(length=12), nullable=False),
        sa.Column('access_token', sa.Text(), nullable=False),
        sa.Column('refresh_token', sa.Text(), nullable=True),
        sa.Column('expires_at', UTCDateTime(), nullable=True),
        sa.Column('connected_by', sa.Integer(), nullable=True),
        sa.Column('connected_at', UTCDateTime(), nullable=False),
        sa.Column('updated_at', UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['credential_id'], ['credentials.id'], name=op.f('fk_oauth_tokens_credential_id_credentials'),
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['connected_by'], ['users.id'], name=op.f('fk_oauth_tokens_connected_by_users'),
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_oauth_tokens')),
        sa.UniqueConstraint('credential_id', 'environment', name='uq_oauth_tokens_credential_id_environment'),
    )
    op.create_index(op.f('ix_oauth_tokens_credential_id'), 'oauth_tokens', ['credential_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_oauth_tokens_credential_id'), table_name='oauth_tokens')
    op.drop_table('oauth_tokens')
