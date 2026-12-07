# SPDX-License-Identifier: AGPL-3.0-or-later
"""the webhook paths each environment holds

A webhook's path is unique in its environment (design of the editor, E4): a table with a unique
index, so two saves at once cannot both take one path (review of plan 09, I3). Filled from the
versions in UAT and production that exist; a path held twice there stays with the workflow seen first.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-27 21:00:00.000000
"""
from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def _paths(definition):
    if isinstance(definition, str):
        definition = json.loads(definition)
    for node in (definition or {}).get("nodes", []):
        path = (node.get("params") or {}).get("path") if node.get("type") == "webhookTrigger" else None
        if isinstance(path, str) and path.strip().strip("/"):
            yield str(node.get("id", ""))[:64], path.strip().strip("/").lower()[:200]


def upgrade() -> None:
    op.create_table('webhook_paths',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('environment', sa.String(length=12), nullable=False),
    sa.Column('path', sa.String(length=200), nullable=False),
    sa.Column('node_id', sa.String(length=64), nullable=False),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_webhook_paths_workflow_id_workflows'),
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_webhook_paths')),
    sa.UniqueConstraint('environment', 'path', name='uq_webhook_paths_environment_path')
    )
    op.create_index(op.f('ix_webhook_paths_workflow_id'), 'webhook_paths', ['workflow_id'], unique=False)
    bind = op.get_bind()
    taken: set[tuple[str, str]] = set()
    rows = []
    for environment, column in (("uat", "uat_version_id"), ("production", "production_version_id")):
        found = bind.execute(sa.text(f"SELECT w.id, v.definition FROM workflows w JOIN workflow_versions v "
                                     f"ON v.id = w.{column} ORDER BY w.id"))
        for workflow_id, definition in found:
            for node_id, path in _paths(definition):
                if (environment, path) not in taken:
                    taken.add((environment, path))
                    rows.append({"workflow_id": workflow_id, "environment": environment, "path": path,
                                 "node_id": node_id})
    if rows:
        bind.execute(sa.text("INSERT INTO webhook_paths (workflow_id, environment, path, node_id) "
                             "VALUES (:workflow_id, :environment, :path, :node_id)"), rows)


def downgrade() -> None:
    op.drop_index(op.f('ix_webhook_paths_workflow_id'), table_name='webhook_paths')
    op.drop_table('webhook_paths')
