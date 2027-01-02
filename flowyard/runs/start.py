# SPDX-License-Identifier: AGPL-3.0-or-later
"""Queueing a run, the one way every trigger starts one (design of runs, B3): by hand, a webhook,
a schedule and the failure of another run. A workflow may have at most MAX_QUEUED runs waiting;
one more is QueueFull (a webhook answers 429).

The workflow's row is locked first, so the runs of one workflow are queued one at a time: the cap
holds under calls at once (review of plan 13, M1), and the trash either finds the new run and
cancels it or comes first and the run is refused as WorkflowGone (I1). A trigger that reads its
workflow before (a webhook, a schedule) asks with while_on that its environment is still on and
holds the version it read."""
from __future__ import annotations

import dataclasses
from datetime import datetime
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import begin_writing
from ..models import Execution, Workflow, WorkflowVersion
from . import records

MAX_QUEUED = 1000
# The starts that wait for a call of their address, and the kind of it: the editor listens for a call of its test address
CALLED = {"webhookTrigger": "webhook", "formTrigger": "form"}


class QueueFull(Exception):
    """The workflow has MAX_QUEUED runs waiting already."""


class WorkflowGone(Exception):
    """The workflow is in the trash, or (while_on) the trigger's environment was switched off or
    holds another version since the trigger read it."""


def _hold(db: Session, workflow_id: int) -> Any:
    """Lock the workflow's row until the transaction ends and read its state again: the row alone (as
    workflows.hold), for PostgreSQL refuses FOR UPDATE on the outer joins a workflow is loaded with."""
    begin_writing(db)
    return db.execute(select(Workflow.deleted_at, Workflow.production_active, Workflow.production_version_id,
                             Workflow.uat_active, Workflow.uat_version_id).where(Workflow.id == workflow_id)
                      .with_for_update()).one_or_none()


def _still_on(db: Session, state: Any, environment: str, version_number: int | None) -> bool:
    on, version_id = (state.production_active, state.production_version_id) if environment == "production" \
        else (state.uat_active, state.uat_version_id)
    return bool(on) and version_id is not None and \
        db.scalar(select(WorkflowVersion.number).where(WorkflowVersion.id == version_id)) == version_number


@dataclasses.dataclass(frozen=True)
class Start:
    """A step that starts its workflow by itself, in an environment that is on."""

    workflow_id: int
    environment: str
    node: dict[str, Any]
    version_id: int
    number: int


BY_THEMSELVES = ("scheduleTrigger", "emailTrigger", "telegramTrigger", "discordTrigger", "jiraTrigger")
# By database: the steps BY_THEMSELVES of each version that is on (its id and when it was saved: SQLite gives a new
# version the number of a deleted one)
_steps: WeakKeyDictionary[Any, dict[tuple[int, datetime], list[dict[str, Any]]]] = WeakKeyDictionary()


def starts_on(db: Session, *types: str) -> list[Start]:
    """The steps of `types` that start workflows by themselves now: what Schedule, Email received, the chats and Jira's
    events ask every few seconds. The steps of a version never change, so each is read once."""
    found = []
    for environment, on, version_id in (("production", Workflow.production_active, Workflow.production_version_id),
                                        ("uat", Workflow.uat_active, Workflow.uat_version_id)):
        found += [(environment, *row) for row in db.execute(
            select(Workflow.id, WorkflowVersion.id, WorkflowVersion.number, WorkflowVersion.saved_at)
            .join(WorkflowVersion, WorkflowVersion.id == version_id)
            .where(on.is_(True), Workflow.deleted_at.is_(None)).order_by(Workflow.id)).all()]
    seen = _steps.get(db.get_bind(), {})
    wanted = {(version_id, saved_at) for _environment, _workflow, version_id, _number, saved_at in found}
    new = {version_id for version_id, saved_at in wanted - seen.keys()}
    read = {version_id: [node for node in definition.get("nodes", []) if node.get("type") in BY_THEMSELVES]
            for version_id, definition in db.execute(
                select(WorkflowVersion.id, WorkflowVersion.definition).where(WorkflowVersion.id.in_(new)))} if new else {}
    _steps[db.get_bind()] = kept = {key: seen[key] if key in seen else read.get(key[0], []) for key in wanted}
    return [Start(workflow_id, environment, node, version_id, number)
            for environment, workflow_id, version_id, number, saved_at in found
            for node in kept[(version_id, saved_at)] if node.get("type") in types]


def queue_start(db: Session, start: Start, items: list[Any]) -> Execution:
    """The run of a step that started its workflow by itself; WorkflowGone when its version is no longer on."""
    version, workflow = db.get(WorkflowVersion, start.version_id), db.get(Workflow, start.workflow_id)
    if version is None or workflow is None:
        raise WorkflowGone()
    return queue_run(db, workflow, environment=start.environment, start_node=start.node, definition=version.definition,
                     version_number=start.number, items=items, while_on=True)


def queue_run(db: Session, workflow: Workflow, *, environment: str, start_node: dict[str, Any],
              definition: dict[str, Any], version_number: int | None, items: list[Any],
              triggered_by: int | None = None, error_of: int | None = None, while_on: bool = False,
              stop_at: str | None = None, reused: dict[str, Any] | None = None, capped: bool = True,
              debug: bool = False, stop_before: bool = False) -> Execution:
    """A queued run of `workflow` that starts with the step `start_node`, which gives `items` on; not
    `capped` for one that never waits in the queue (a call with Wait; review of plan 20, M5)."""
    state = _hold(db, workflow.id)
    if state is None or state.deleted_at is not None or \
            (while_on and not _still_on(db, state, environment, version_number)):
        raise WorkflowGone()
    # + 0: SQLite then takes the index by status; by workflow it read every finished run, the write lock held
    waiting = db.scalar(select(func.count()).select_from(Execution).where(Execution.workflow_id + 0 == workflow.id,
                                                                          Execution.status == "queued")) or 0
    if capped and waiting >= MAX_QUEUED:
        raise QueueFull()
    execution = records.create(db, workflow=workflow, environment=environment, trigger_type=start_node["type"],
                               start_node_id=start_node["id"], definition=definition, version_number=version_number,
                               triggered_by=triggered_by, start_items=items)
    execution.error_of_execution_id = error_of
    execution.stop_at, execution.reused = stop_at, reused or None  # a run to a step (plan 19)
    execution.debug, execution.stop_before = debug, stop_before  # a debug run, listed nowhere (plan 26)
    db.flush()
    return execution
