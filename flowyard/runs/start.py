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

from collections.abc import Iterator
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from ..models import Execution, Workflow, WorkflowVersion
from . import records

MAX_QUEUED = 1000


class QueueFull(Exception):
    """The workflow has MAX_QUEUED runs waiting already."""


class WorkflowGone(Exception):
    """The workflow is in the trash, or (while_on) the trigger's environment was switched off or
    holds another version since the trigger read it."""


def _hold(db: Session, workflow_id: int) -> Any:
    """Lock the workflow's row until the transaction ends and read its state again. A plain
    SELECT ... FOR UPDATE (as workflow_versions._lock_workflow: PostgreSQL refuses FOR UPDATE on
    the outer joins a workflow is loaded with); on SQLite a no-op UPDATE takes the write lock."""
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(Workflow).where(Workflow.id == workflow_id).values(id=Workflow.id)
                   .execution_options(synchronize_session=False))
    return db.execute(select(Workflow.deleted_at, Workflow.production_active, Workflow.production_version_id,
                             Workflow.uat_active, Workflow.uat_version_id).where(Workflow.id == workflow_id)
                      .with_for_update()).one_or_none()


def _still_on(db: Session, state: Any, environment: str, version_number: int | None) -> bool:
    on, version_id = (state.production_active, state.production_version_id) if environment == "production" \
        else (state.uat_active, state.uat_version_id)
    return bool(on) and version_id is not None and \
        db.scalar(select(WorkflowVersion.number).where(WorkflowVersion.id == version_id)) == version_number


def switched_on(db: Session) -> Iterator[tuple[Workflow, str, WorkflowVersion]]:
    """(workflow, environment, version) of every environment that is on, with its version: what the starts that
    happen by themselves (Schedule, Email received, the chat starts) look at."""
    found = select(Workflow).where(Workflow.deleted_at.is_(None), or_(
        Workflow.production_active.is_(True), Workflow.uat_active.is_(True)))
    for workflow in db.scalars(found):
        for environment, on in (("production", workflow.production_active), ("uat", workflow.uat_active)):
            if not on:
                continue
            version = workflow.production_version if environment == "production" else workflow.uat_version
            if version is not None:
                yield workflow, environment, version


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
    waiting = db.scalar(select(func.count()).select_from(Execution).where(Execution.workflow_id == workflow.id,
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
