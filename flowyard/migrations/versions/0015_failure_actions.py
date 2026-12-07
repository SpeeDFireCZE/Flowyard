# SPDX-License-Identifier: AGPL-3.0-or-later
"""the Workflow on error moves into the start steps as their Action on failure

Spec 2026-11-28-flowyard-action-on-failure-design.md (plan 17, Task 7): a workflow's
error_workflow_id (chosen by error_workflow_set_by) becomes settings.on_failure
{"run": "workflow", "workflow": id, "set_by": id} of each start step without an action (not On
error) of its newest, UAT and production versions, and of its runs that wait or run (they read the
action from their own copy of the definition); then the two columns go. Going back fills them
from the production version's first start step that runs a workflow.

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-28 22:00:00.000000
"""
from __future__ import annotations

import copy
import json

import sqlalchemy as sa
from alembic import op


revision = '0015'
down_revision = '0014'
branch_labels = None
depends_on = None

# The start steps of 0015 (nodes/steps.py, group "trigger"), without On error.
STARTS = ("manualTrigger", "webhookTrigger", "scheduleTrigger")
versions = sa.table('workflow_versions', sa.column('id', sa.Integer()), sa.column('definition', sa.JSON()))
executions = sa.table('executions', sa.column('id', sa.Integer()), sa.column('workflow_id', sa.Integer()),
                      sa.column('status', sa.String()), sa.column('definition', sa.JSON()))


def _loaded(definition):
    return json.loads(definition) if isinstance(definition, str) else definition


def _with_action(definition, action):
    changed = copy.deepcopy(_loaded(definition) or {})
    touched = False
    for node in changed.get("nodes", []):
        if node.get("type") not in STARTS:
            continue
        settings = node.get("settings") if isinstance(node.get("settings"), dict) else {}
        if "on_failure" not in settings:
            node["settings"] = {**settings, "on_failure": dict(action)}
            touched = True
    return changed if touched else None


def upgrade() -> None:
    bind = op.get_bind()
    chosen = bind.execute(sa.text("SELECT id, error_workflow_id, error_workflow_set_by FROM workflows "
                                  "WHERE error_workflow_id IS NOT NULL ORDER BY id")).all()
    for workflow_id, error_workflow_id, set_by in chosen:
        action = {"run": "workflow", "workflow": error_workflow_id}
        if set_by is not None:
            action["set_by"] = set_by
        ids = {row[0] for row in bind.execute(sa.text(
            "SELECT uat_version_id FROM workflows WHERE id = :id UNION SELECT production_version_id FROM workflows "
            "WHERE id = :id UNION SELECT MAX(id) FROM workflow_versions WHERE workflow_id = :id"), {"id": workflow_id})
            if row[0] is not None}
        for version_id, definition in bind.execute(sa.select(versions.c.id, versions.c.definition)
                                                   .where(versions.c.id.in_(sorted(ids)))).all():
            changed = _with_action(definition, action)
            if changed is not None:
                bind.execute(versions.update().where(versions.c.id == version_id).values(definition=changed))
        going_on = bind.execute(sa.select(executions.c.id, executions.c.definition).where(
            executions.c.workflow_id == workflow_id, executions.c.status.in_(("queued", "running")))).all()
        for execution_id, definition in going_on:
            changed = _with_action(definition, action)
            if changed is not None:
                bind.execute(executions.update().where(executions.c.id == execution_id).values(definition=changed))
    with op.batch_alter_table('workflows') as batch:
        batch.drop_constraint(op.f('fk_workflows_error_workflow_set_by_users'), type_='foreignkey')
        batch.drop_column('error_workflow_set_by')
        batch.drop_constraint(op.f('fk_workflows_error_workflow_id_workflows'), type_='foreignkey')
        batch.drop_column('error_workflow_id')


def downgrade() -> None:
    with op.batch_alter_table('workflows') as batch:
        batch.add_column(sa.Column('error_workflow_id', sa.Integer(), nullable=True))
        batch.create_foreign_key(op.f('fk_workflows_error_workflow_id_workflows'), 'workflows', ['error_workflow_id'],
                                 ['id'], ondelete='SET NULL')
        batch.add_column(sa.Column('error_workflow_set_by', sa.Integer(), nullable=True))
        batch.create_foreign_key(op.f('fk_workflows_error_workflow_set_by_users'), 'users', ['error_workflow_set_by'],
                                 ['id'], ondelete='SET NULL')
    bind = op.get_bind()
    found = bind.execute(sa.text("SELECT w.id, v.definition FROM workflows w JOIN workflow_versions v "
                                 "ON v.id = w.production_version_id ORDER BY w.id")).all()
    existing = {row[0] for row in bind.execute(sa.text("SELECT id FROM workflows"))}
    users = {row[0] for row in bind.execute(sa.text("SELECT id FROM users"))}
    for workflow_id, definition in found:
        for node in (_loaded(definition) or {}).get("nodes", []):
            action = (node.get("settings") or {}).get("on_failure") if isinstance(node.get("settings"), dict) else None
            if node.get("type") in STARTS and isinstance(action, dict) and action.get("run") == "workflow" \
                    and action.get("workflow") in existing:
                bind.execute(sa.text("UPDATE workflows SET error_workflow_id = :chosen, error_workflow_set_by = :by "
                                     "WHERE id = :id"),
                             {"chosen": action["workflow"], "id": workflow_id,
                              "by": action.get("set_by") if action.get("set_by") in users else None})
                break
