# SPDX-License-Identifier: AGPL-3.0-or-later
"""What Flowyard keeps beside a step, outside its definition (never in a version, an export or a copy): a webhook's
tokens (webhook_tokens.py) and a form's login (form_logins.py). Who may set it, and when it goes with its step."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import workflows
from ..i18n_keys import N_
from ..models import User, Workflow, WorkflowDraft, utcnow
from ..models.runs import MAX_NODE_ID
from ..projects import FieldProblem, Invalid

NO_STEP = N_("There is no such step.")
KEPT_A_WHILE = timedelta(days=1)


def editable(db: Session, actor: User, workflow_id: int, node_id: Any) -> Workflow:
    """The workflow, when `actor` may edit it; Invalid for a step id it could not have."""
    workflow = workflows.get_as(db, actor, workflow_id, "editor")
    if not isinstance(node_id, str) or not 0 < len(node_id) <= MAX_NODE_ID:
        raise Invalid([FieldProblem("node_id", NO_STEP)])
    return workflow


def left_behind(db: Session, workflow: Workflow, kind: Any, made_at: Any, started_from: datetime) -> list[Any]:
    """After a save, the rows of `kind` whose step neither the version in UAT nor the one in production nor anybody's
    draft holds; only those made (`made_at`) before the version the editor started from and over a day ago: a step
    being added and tried meanwhile (the test address takes the editor's content) keeps its own."""
    before = min(started_from, utcnow() - KEPT_A_WHILE)
    old = db.scalars(select(kind).where(kind.workflow_id == workflow.id, made_at <= before)).all()
    if not old:
        return []
    definitions = [version.definition for version in (workflow.uat_version, workflow.production_version) if version]
    definitions += db.scalars(select(WorkflowDraft.definition).where(WorkflowDraft.workflow_id == workflow.id))
    held = {node.get("id") for definition in definitions for node in (definition or {}).get("nodes", [])
            if isinstance(node, dict)}
    return [row for row in old if row.node_id not in held]
