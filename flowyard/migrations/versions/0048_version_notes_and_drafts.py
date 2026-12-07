# SPDX-License-Identifier: AGPL-3.0-or-later
"""Version notes and workflow drafts

The owner, 7. 12.: a version keeps the name and notes given at its save (title, note); a workflow being worked on
keeps each person's unsaved changes as a draft (workflow_drafts), one for each person and workflow. The notes are a
table of their own (workflow_version_notes): the versions' table stays as it was.

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-07 18:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0048'
down_revision = '0047'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'workflow_version_notes',
        sa.Column('version_id', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(length=120), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['version_id'], ['workflow_versions.id'],
                                name=op.f('fk_workflow_version_notes_version_id_workflow_versions'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('version_id', name=op.f('pk_workflow_version_notes')),
    )
    op.create_table(
        'workflow_drafts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('workflow_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('base_version', sa.Integer(), nullable=False),
        sa.Column('definition', sa.JSON(), nullable=False),
        sa.Column('updated_at', UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_workflow_drafts_workflow_id_workflows'),
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_workflow_drafts_user_id_users'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_workflow_drafts')),
        sa.UniqueConstraint('workflow_id', 'user_id', name='uq_workflow_drafts_workflow_id_user_id'),
    )
    op.create_index(op.f('ix_workflow_drafts_user_id'), 'workflow_drafts', ['user_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_workflow_drafts_user_id'), table_name='workflow_drafts')
    op.drop_table('workflow_drafts')
    op.drop_table('workflow_version_notes')
