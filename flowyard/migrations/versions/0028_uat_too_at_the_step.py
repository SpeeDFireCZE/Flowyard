# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run in UAT too at the steps Schedule and Email received

Spec 2026-12-03-flowyard-workflow-page-windows-design.md (plan 28b): the workflow's switch "Schedule in UAT too"
becomes the steps' switch uat_too. Every workflow that had it on gets uat_too in the Schedule and Email received
steps of its UAT version (so what ran in UAT still runs), then the column goes. Going back adds the column, on
where the UAT version's step says so.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-03 12:00:00.000000
"""
from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = '0028'
down_revision = '0027'
branch_labels = None
depends_on = None

STARTS = ("scheduleTrigger", "emailTrigger")


def _definition(value):
    return json.loads(value) if isinstance(value, str) else value


def upgrade() -> None:
    conn = op.get_bind()
    # every version of such a workflow, not only UAT's: the editor opens the newest, and a save to UAT of it (or of an
    # older one) must keep running in UAT; production ignores the switch (review of plan 28b, I2)
    rows = conn.execute(sa.text(
        "SELECT v.id, v.definition FROM workflows w JOIN workflow_versions v ON v.workflow_id = w.id "
        "WHERE w.uat_schedule_enabled = :on"), {"on": True}).all()
    versions = sa.table("workflow_versions", sa.column("id", sa.Integer), sa.column("definition", sa.JSON))
    for version_id, stored in rows:
        definition = _definition(stored)
        changed = False
        for node in definition.get("nodes", []) if isinstance(definition, dict) else []:
            if isinstance(node, dict) and node.get("type") in STARTS:
                node["params"] = {**(node.get("params") or {}), "uat_too": True}
                changed = True
        if changed:
            conn.execute(versions.update().where(versions.c.id == version_id).values(definition=definition))
    with op.batch_alter_table('workflows') as batch:
        batch.drop_column('uat_schedule_enabled')


def downgrade() -> None:
    with op.batch_alter_table('workflows') as batch:
        batch.add_column(sa.Column('uat_schedule_enabled', sa.Boolean(), nullable=False, server_default=sa.false()))
    conn = op.get_bind()
    for workflow_id, stored in conn.execute(sa.text(
            "SELECT w.id, v.definition FROM workflows w JOIN workflow_versions v ON v.id = w.uat_version_id")).all():
        definition = _definition(stored)
        if any(isinstance(node, dict) and node.get("type") in STARTS and (node.get("params") or {}).get("uat_too")
               for node in (definition.get("nodes", []) if isinstance(definition, dict) else [])):
            conn.execute(sa.text("UPDATE workflows SET uat_schedule_enabled = :on WHERE id = :id"),
                         {"on": True, "id": workflow_id})
    # the steps lose the switch: the older code refuses a parameter it does not know (review of plan 28b, minor 6)
    versions = sa.table("workflow_versions", sa.column("id", sa.Integer), sa.column("definition", sa.JSON))
    for version_id, stored in conn.execute(sa.text("SELECT id, definition FROM workflow_versions")).all():
        definition = _definition(stored)
        nodes = definition.get("nodes", []) if isinstance(definition, dict) else []
        if any(isinstance(node, dict) and "uat_too" in (node.get("params") or {}) for node in nodes):
            for node in nodes:
                if isinstance(node, dict) and isinstance(node.get("params"), dict):
                    node["params"].pop("uat_too", None)
            conn.execute(versions.update().where(versions.c.id == version_id).values(definition=definition))
