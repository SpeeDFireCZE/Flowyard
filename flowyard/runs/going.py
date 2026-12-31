# SPDX-License-Identifier: AGPL-3.0-or-later
"""What runs now and what waits for a place, in the whole instance, for its admins (Settings → Runs; plan 97). A run that waits for an answer
holds nothing and is not there."""
from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, joinedload

from ..db import clock
from ..models import Execution, ExecutionStep, Project, User, Workflow
from ..projects import NotFound, by_id
from . import service

MOST = 100
Held = Callable[[int], tuple[str, float] | None]  # a run's id -> the step it is at and for how many seconds, of one this server runs


@dataclasses.dataclass(frozen=True)
class Going:
    id: int
    workflow_id: int
    workflow: str
    project: Project
    status: str
    is_trashed: bool  # its workflow, or the project of that: the run goes on to its end, and there is no page of it
    is_asked: bool  # somebody asked it to stop
    environment: str
    trigger_type: str
    starter: str | None
    begun: datetime  # when it started, or was queued: its name everywhere
    seconds: int  # it runs, or waits in the queue
    step: str | None
    is_after: bool  # `step` is the last one it finished: another server runs it, and tells no more
    step_seconds: int | None


@dataclasses.dataclass(frozen=True)
class Now:
    rows: Sequence[Going]
    running: int
    queued: int


def on(db: Session, held: Held, most: int = MOST) -> Now:
    """Those that run, the longest first, then the queue in its order."""
    live = Execution.status.in_(("running", "queued"))
    counts = dict(db.execute(select(Execution.status, func.count()).where(live).group_by(Execution.status)).all())
    since = case((Execution.status == "running", func.coalesce(Execution.resumed_at, Execution.started_at)), else_=Execution.queued_at)
    found = db.execute(
        select(Execution.id, Execution.status, Execution.cancel_requested, Execution.environment, Execution.trigger_type, Execution.queued_at,
               Execution.started_at, since.label("since"), Workflow, User.name.label("starter"))
        .join(Workflow, Workflow.id == Execution.workflow_id).outerjoin(User, User.id == Execution.triggered_by)
        .options(joinedload(Workflow.project).joinedload(Project.owner)).where(live)
        .order_by(case((Execution.status == "running", 0), else_=1), since, Execution.id).limit(most)).all()
    now, finished = clock(db), _last_finished(db, [row.id for row in found if row.status == "running"])
    rows = [_going(row, now, held(row.id) if row.status == "running" else None, finished.get(row.id)) for row in found]
    return Now(rows, counts.get("running", 0), counts.get("queued", 0))


def _going(row: Any, now: datetime, at: tuple[str, float] | None, finished: str | None) -> Going:
    """A row of on(). `at`: as Held gives it; `finished`: the last step it finished."""
    workflow = row.Workflow
    return Going(
        id=row.id, workflow_id=workflow.id, workflow=workflow.name, project=workflow.project, status=row.status,
        is_trashed=workflow.deleted_at is not None or workflow.project.deleted_at is not None, is_asked=row.cancel_requested,
        environment=row.environment, trigger_type=row.trigger_type, starter=row.starter,
        begun=row.started_at or row.queued_at, seconds=max(0, int((now - (row.since or row.queued_at)).total_seconds())),
        step=at[0] if at else finished, is_after=at is None and finished is not None, step_seconds=int(at[1]) if at else None)


def stop(db: Session, admin: User, run_id: int, *, ip: str | None = None) -> Execution:
    """Stop any run of the instance, for one of its admins (the route sees to that): of a workflow in the trash too, which is found nowhere else."""
    execution = by_id(db, Execution, run_id)
    if execution is None:
        raise NotFound()
    return service.stop(db, admin, execution, ip=ip)


def _last_finished(db: Session, run_ids: list[int]) -> dict[int, str]:
    """The name of the step that each of the runs finished last."""
    if not run_ids:
        return {}
    last = select(ExecutionStep.execution_id, func.max(ExecutionStep.position).label("position")).where(
        ExecutionStep.execution_id.in_(run_ids)).group_by(ExecutionStep.execution_id).subquery()
    names = select(ExecutionStep.execution_id, ExecutionStep.node_name).join(
        last, (last.c.execution_id == ExecutionStep.execution_id) & (last.c.position == ExecutionStep.position))
    return dict(db.execute(names).all())
