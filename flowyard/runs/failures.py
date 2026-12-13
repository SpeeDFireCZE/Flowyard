# SPDX-License-Identifier: AGPL-3.0-or-later
"""Action on failure (spec 2026-11-28-flowyard-action-on-failure-design.md; before: Workflow on error,
design of runs B3): a production run that ends with an error runs the action of the start step that
began it, as the run's own definition says (settings.on_failure; runs/failure_actions.py says who
chose a workflow): a step On error of the same flow, in the same version, or the first step On error
of another workflow's production version - each with what failed. Another workflow does not start
when the choice no longer holds (problem()): it is gone or in the trash, its production version has
no step On error, or the one who chose it may no longer run it. A run of a step On error that fails
runs no action (no chain), nor does a run outside production."""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from .. import i18n, instance_settings, roles
from ..i18n_keys import N_
from ..models import Execution, User, Workflow
from .start import QueueFull, WorkflowGone, queue_run

GONE = N_("The workflow chosen for errors is gone.")
NO_STEP = N_("The workflow chosen for errors has no step On error in production any more.")
MAY_NOT_RUN = N_("Who chose the workflow for errors may no longer run it.")
log = logging.getLogger("flowyard.runs")


def error_step(workflow: Workflow) -> dict[str, Any] | None:
    """The step On error of the workflow's production version, if it has one."""
    version = workflow.production_version
    return next((node for node in (version.definition.get("nodes", []) if version else [])
                 if node.get("type") == "errorTrigger"), None)


def action_of(execution: Execution) -> dict[str, Any] | None:
    """The action on failure of the step that began the run, in the run's own definition."""
    start = next((node for node in execution.definition.get("nodes", []) if node.get("id") == execution.start_node_id),
                 None)
    settings = (start or {}).get("settings")
    action = settings.get("on_failure") if isinstance(settings, dict) else None
    return action if isinstance(action, dict) else None


def problem(db: Session, action: dict[str, Any]) -> str | None:
    """Why an action that runs another workflow would not start now (a translation key), None when it would."""
    chosen = db.get(Workflow, action.get("workflow")) if isinstance(action.get("workflow"), int) else None
    if chosen is None or chosen.deleted_at is not None:
        return GONE
    if error_step(chosen) is None:
        return NO_STEP
    chooser = db.get(User, action["set_by"]) if isinstance(action.get("set_by"), int) else None
    # an account turned off still counts, as a version's author does (plan 82: the action went dead with it)
    if chooser is None or not roles.at_least(roles.standing_role(db, chooser, chosen), "runner"):
        return MAY_NOT_RUN
    return None


def _failure_item(db: Session, execution: Execution, workflow: Workflow, public_origin: str | None) -> dict[str, Any]:
    language = instance_settings.instance_language(db)
    failed_step = next((node.get("name") for node in execution.definition.get("nodes", [])
                        if node.get("id") == execution.error_node_id), execution.error_node_id)
    address = f"/workflows/{workflow.id}/runs/{execution.id}"
    return {"json": {"workflow": {"id": workflow.id, "name": workflow.name}, "execution": {
        "id": execution.id, "url": (public_origin or "") + address, "environment": execution.environment,
        "trigger": execution.trigger_type,
        "started_at": execution.started_at.isoformat() if execution.started_at else None,
        "error": i18n.translate_with(execution.error_message, language, **(execution.error_values or {}))
        if execution.error_message else None, "error_step": failed_step}}}


def start_failure_action(db: Session, execution: Execution, *, public_origin: str | None) -> int | None:
    """Queue the run of the action on failure of a failed production run; its id, or None."""
    if execution.environment != "production" or execution.status != "error" or execution.trigger_type == "errorTrigger":
        return None
    action = action_of(execution)
    workflow = db.get(Workflow, execution.workflow_id)
    if action is None or workflow is None:
        return None
    if action.get("run") == "step":
        step = next((node for node in execution.definition.get("nodes", [])
                     if node.get("id") == action.get("node") and node.get("type") == "errorTrigger"), None)
        if step is None:
            return None
        target, definition, version_number = workflow, execution.definition, execution.version_number
    elif action.get("run") == "workflow":
        reason = problem(db, action)
        if reason is not None:  # the log says why (the editor's window too; review of plan 17, I-3)
            log.warning("run %s: its action on failure did not start: %s", execution.id, reason)
            return None
        target = db.get(Workflow, action["workflow"])
        step, version = error_step(target), target.production_version
        definition, version_number = version.definition, version.number
    else:
        return None
    item = _failure_item(db, execution, workflow, public_origin)
    try:
        return queue_run(db, target, environment="production", start_node=step, definition=definition,
                         version_number=version_number, items=[item], error_of=execution.id).id
    except (QueueFull, WorkflowGone):
        return None
