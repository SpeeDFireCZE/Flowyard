# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who chose the workflow of an Action on failure (spec 2026-11-28-flowyard-action-on-failure-design.md;
plan 17, Task 6). A start step's settings.on_failure {"run": "workflow", "workflow": id, "set_by": id}
runs another workflow when a production run fails, as long as set_by may run it (failures.py). The
server says who set_by is, never the client: a save keeps the set_by of the newest version's same
step when it names the same workflow (so one who cannot see it saves the flow unchanged), else the
saver chooses it and must see it, run it, and it must have a step On error in production. A copy
keeps it only for one who may run it. A workflow or an account deleted for good is forgotten in the
versions (forget(); SQLite may give its id to a new one). definitions.py checks the shape."""
from __future__ import annotations

import copy
from typing import Any

from sqlalchemy import String, cast, or_, select
from sqlalchemy.orm import Session

from .. import definitions, i18n, projects, roles, workflows
from ..engine import listed, settings_of
from ..models import User, Workflow, WorkflowDraft, WorkflowVersion
from ..principals import Viewer
from .failures import error_step, problem


def _actions(definition: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """The actions on failure, by the id of their start step."""
    found = {node["id"]: settings_of(node).get("on_failure") for node in (definition or {}).get("nodes", [])}
    return {node_id: action for node_id, action in found.items() if isinstance(action, dict)}


def _workflow_actions(definition: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Those that run a workflow."""
    return {node_id: action for node_id, action in _actions(definition).items() if action.get("run") == "workflow"}


def may_choose(db: Session, actor: User, chosen_id: int, *, itself: int | None = None) -> bool:
    """Whether `actor` may make a failure run the workflow `chosen_id`: not the workflow itself (its
    own steps On error are the other choice), one they see and may run, with a step On error in its
    production version."""
    if chosen_id == itself:
        return False
    try:
        chosen = workflows.get_visible(db, actor, chosen_id)
    except projects.NotFound:
        return False
    return roles.at_least(roles.workflow_role(db, actor, chosen), "runner") and error_step(chosen) is not None


def hold(db: Session, actor: User, workflow: Workflow, definition: dict[str, Any],
         newest: dict[str, Any] | None) -> tuple[dict[str, Any], list[definitions.Problem]]:
    """The definition to save, with set_by as the server says, and the problems of the actions the
    actor may not choose (at the start step's field on_failure)."""
    held = copy.deepcopy(definition)
    before = _workflow_actions(newest)
    problems = []
    for node_id, action in _workflow_actions(held).items():
        kept = before.get(node_id)
        if kept is not None and kept.get("workflow") == action["workflow"]:
            # As it was, also without one who chose it (an account deleted since): it starts nothing
            # until somebody chooses it again (review of plan 17, minor 3), and the editor says why.
            if "set_by" in kept:
                action["set_by"] = kept["set_by"]
            else:
                action.pop("set_by", None)
        elif may_choose(db, actor, action["workflow"], itself=workflow.id):
            action["set_by"] = actor.id
        else:
            problems.append(definitions.Problem(node_id, "on_failure", workflows.NOT_FOR_ERRORS))
    return held, problems


def for_copy(db: Session, actor: User, definition: dict[str, Any]) -> dict[str, Any]:
    """A copy's definition: an action that runs a workflow stays, chosen by `actor`, only when they may
    choose it; otherwise the start step has none. One that runs a step of the flow stays as it is."""
    copied = copy.deepcopy(definition)
    actions = _workflow_actions(copied)
    for node in copied.get("nodes", []):
        action = actions.get(node["id"])
        if action is None:
            continue
        if may_choose(db, actor, action["workflow"]):
            action["set_by"] = actor.id
        else:
            del node["settings"]["on_failure"]
    return copied


def chosen(db: Session, viewer: Viewer, workflow: Workflow) -> dict[str, dict[str, Any]]:
    """What the start steps of the newest version chose to run, by step: the workflow, its name only
    for one who sees it, and why it would not start now (failures.problem(), translated; only for
    one who sees it). The editor's window says it (review of plan 17, I-3)."""
    newest = db.scalar(select(WorkflowVersion).where(WorkflowVersion.workflow_id == workflow.id)
                       .order_by(WorkflowVersion.number.desc()).limit(1))
    found = {}
    for node_id, action in _workflow_actions(newest.definition if newest else None).items():
        try:
            seen = workflows.get_visible(db, viewer, action["workflow"])
        except projects.NotFound:
            seen = None
        reason = problem(db, action) if seen is not None else None
        found[node_id] = {"workflow": action["workflow"], "name": seen.name if seen is not None else None,
                          "problem": i18n.translate(reason) if reason else None}
    return found


def forget(db: Session, *, workflow_id: int | None = None, user_id: int | None = None) -> None:
    """A workflow or an account deleted for good: no action of a version or a draft names it any more, as the
    foreign keys of the Workflow on error did (ON DELETE SET NULL). An action that ran the workflow goes; one the
    account chose stays without its chooser, and starts nothing until somebody chooses it again."""
    held = [one for kind in (WorkflowVersion, WorkflowDraft) for one in db.scalars(select(kind).where(
        or_(cast(kind.definition, String).like("%on_failure%"), cast(kind.definition, String).like("%runWorkflow%"))))]
    for version in held:
        changed, touched = copy.deepcopy(version.definition), False
        for node in listed(changed, "nodes"):  # an older draft may hold anything
            # Run a workflow names a workflow too (review of plan 20, I5): it calls nothing until chosen again
            params = node.get("params")
            if workflow_id is not None and node.get("type") == "runWorkflow" and isinstance(params, dict) \
                    and params.get("workflow") == workflow_id:
                params["workflow"] = None
                touched = True
            settings = settings_of(node)
            action = settings.get("on_failure")
            if not isinstance(action, dict) or action.get("run") != "workflow":
                continue
            if workflow_id is not None and action.get("workflow") == workflow_id:
                del settings["on_failure"]
                touched = True
            elif user_id is not None and action.get("set_by") == user_id:
                del action["set_by"]
                touched = True
        if touched:
            version.definition = changed
    db.flush()


def changes(before: dict[str, Any] | None, after: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    """The actions a save changed, whoever chose them, by start step (None: taken away), for the audit log (review of
    plan 17, minor 5: as workflow.error_workflow_set was)."""
    old, new = ({node_id: {name: value for name, value in action.items() if name != "set_by"}
                 for node_id, action in _actions(definition).items()} for definition in (before, after))
    return {node_id: new.get(node_id) for node_id in sorted(set(old) | set(new)) if old.get(node_id) != new.get(node_id)}
