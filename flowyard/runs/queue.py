# SPDX-License-Identifier: AGPL-3.0-or-later
"""The queue of runs in the database (design of runs, B5): a queued run is taken by one worker with
a conditional UPDATE, holds a lease its worker renews, and a run whose lease ran out (its server was
stopped or killed) ends as an interrupted error. The functions write in the caller's session; the
caller commits."""
from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from .. import insights, maintenance
from ..i18n_keys import N_
from ..models import Execution, Workflow
from . import approvals

LEASE = timedelta(seconds=60)
INTERRUPTED = N_("The run was interrupted by a restart of the server.")
CLAIM_TRIES = 5  # queued runs looked at when others take the oldest ones meanwhile
FINISHED = ("success", "error", "canceled")


def any_queued(db: Session) -> bool:
    """Whether a run waits to be taken (plan 75: a worker that took one wakes another for it)."""
    return db.scalar(select(Execution.id).where(Execution.status == "queued").limit(1)) is not None


def claim(db: Session, worker_id: str, now: datetime) -> int | None:
    """The oldest queued run, now running for `worker_id`; None when there is none (or the others
    took them all first). A queued run whose workflow is in the trash is canceled instead: whatever
    queued it, it never runs (review of plan 13, I1)."""
    if maintenance.on():  # the database moves (plan 48): no run starts
        return None
    found = db.execute(select(Execution.id, Workflow.deleted_at).join(Workflow, Workflow.id == Execution.workflow_id)
                       .where(Execution.status == "queued")
                       .order_by(Execution.queued_at, Execution.id).limit(CLAIM_TRIES)).all()
    for execution_id, trashed in found:
        if trashed is not None:  # ended as any run ends: a request it waited for closed (review of plans 34-36)
            _end(db, execution_id, Execution.status == "queued", status="canceled", now=now)
            continue
        taken = db.execute(update(Execution).where(Execution.id == execution_id, Execution.status == "queued")
                           .values(status="running", started_at=func.coalesce(Execution.started_at, now), resumed_at=now,
                                   worker_id=worker_id, lease_until=now + LEASE)
                           .execution_options(synchronize_session=False)).rowcount
        if taken:
            return execution_id
    return None


def renew(db: Session, execution_id: int, worker_id: str, now: datetime) -> bool:
    """Renew the lease of a running run; False when it is no longer this worker's."""
    return bool(db.execute(update(Execution).where(Execution.id == execution_id, _held(worker_id))
                           .values(lease_until=now + LEASE).execution_options(synchronize_session=False)).rowcount)


def cancel_requested(db: Session, execution_ids: list[int]) -> set[int]:
    """Which of these runs somebody asked to stop."""
    if not execution_ids:
        return set()
    return set(db.scalars(select(Execution.id).where(Execution.id.in_(execution_ids),
                                                     Execution.cancel_requested.is_(True))))


def _end(db: Session, execution_id: int, condition: Any, *, status: str, now: datetime,
         error_message: str | None = None, error_values: dict[str, Any] | None = None,
         error_node_id: str | None = None) -> bool:
    """End a run in one conditional UPDATE (review of plan 12, I1: a read and a write apart let two
    ends of one run both pass); False when `condition` no longer holds."""
    duration = _worked(db, execution_id, now)
    ended = bool(db.execute(update(Execution).where(Execution.id == execution_id, condition).values(
        status=status, error_message=error_message, error_values=error_values, error_node_id=error_node_id,
        finished_at=now, duration_ms=duration, lease_until=None,
        reused=None,  # what it took from the last run is in the records of its steps now (plan 19)
    ).execution_options(synchronize_session=False)).rowcount)
    if ended:  # the sums of insights, in the same transaction as the end (design of runs, B8)
        insights.record_end(db, execution_id)
        approvals.close_for_run(db, execution_id)
    return ended


def _worked(db: Session, execution_id: int, now: datetime) -> int:
    """The time a run worked up to `now`: before its last wake, and since it was taken (plan 35: waiting is none)."""
    found = db.execute(select(Execution.status, Execution.started_at, Execution.resumed_at, Execution.worked_ms)
                       .where(Execution.id == execution_id)).one_or_none()
    if found is None:
        return 0
    if found.status != "running":  # one that waits for an answer, or in the queue after it, works no more
        return found.worked_ms or 0
    since = found.resumed_at or found.started_at or now
    return (found.worked_ms or 0) + max(0, int((now - since).total_seconds() * 1000))


def pause_owned(db: Session, execution_id: int, worker_id: str, *, now: datetime) -> bool:
    """A run its worker holds waits now for an answer (plan 35): no lease, no worker, its working time so far kept;
    False when it is no longer this worker's."""
    worked = _worked(db, execution_id, now)
    return bool(db.execute(update(Execution).where(Execution.id == execution_id, _held(worker_id),
                                                   Execution.cancel_requested.is_(False))  # Stop wins (review)
                           .values(status="waiting", worked_ms=worked, worker_id=None, lease_until=None)
                           .execution_options(synchronize_session=False)).rowcount)


def finish_owned(db: Session, execution_id: int, worker_id: str, *, status: str, now: datetime,
                 error_message: str | None = None, error_values: dict[str, Any] | None = None,
                 error_node_id: str | None = None) -> bool:
    """The end of a run its worker still holds; False (and nothing written) when the run is no longer
    its own (a stop or a restart ended it meanwhile)."""
    return _end(db, execution_id, _held(worker_id), status=status, now=now, error_message=error_message,
                error_values=error_values, error_node_id=error_node_id)


def _held(worker_id: str) -> Any:
    return and_(Execution.worker_id == worker_id, Execution.status == "running")


def recover(db: Session, now: datetime, mine: Collection[int] = ()) -> list[int]:
    """End the running runs whose lease ran out as interrupted; their ids (a worker that renewed the
    lease meanwhile keeps its run). Such a run ends at its last sign of life, the last renewal of
    its lease, not when a server finds it: the downtime is no time it ran (review of plan 14, M3).
    `mine`: runs this server is running now, whatever the clock says (audit of 24. 12.: it stepped forward)."""
    gone = db.execute(select(Execution.id, Execution.started_at, Execution.lease_until)
                      .where(Execution.status == "running", Execution.lease_until < now)).all()
    return [execution_id for execution_id, started, lease_until in gone if execution_id not in mine
            and _interrupted(db, execution_id, and_(Execution.status == "running", Execution.lease_until < now),
                             min(now, max(started or now, lease_until - LEASE)))]


def interrupt(db: Session, execution_id: int, worker_id: str, now: datetime) -> bool:
    """End a run of this worker that did not finish in time at a stop, as interrupted."""
    return _interrupted(db, execution_id, _held(worker_id), now)


def _interrupted(db: Session, execution_id: int, condition: Any, now: datetime) -> bool:
    """The end of a run whose server went: an error, or stopped when somebody had asked for that."""
    if cancel_requested(db, [execution_id]):
        return _end(db, execution_id, condition, status="canceled", now=now)
    return _end(db, execution_id, condition, status="error", error_message=INTERRUPTED, now=now)


def cancel(db: Session, execution_id: int, now: datetime) -> Execution:
    """Stop a run: one in the queue, or that waits for an answer (plan 35), at once; a running one at its next step or
    item (its worker reads the request). A finished run stays as it is."""
    # the request first: it holds the row, so the run changes its state before it or after the end, never in between
    db.execute(update(Execution).where(Execution.id == execution_id, Execution.status.not_in(FINISHED))
               .values(cancel_requested=True).execution_options(synchronize_session=False))
    _end(db, execution_id, Execution.status.in_(("queued", "waiting")), status="canceled", now=now)
    execution = db.get(Execution, execution_id, populate_existing=True)
    if execution is None:
        raise LookupError(execution_id)
    return execution
