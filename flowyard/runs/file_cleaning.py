# SPDX-License-Identifier: AGPL-3.0-or-later
"""The files of runs deleted before their runs are (plan 90; the owner, 27. 12. 2026): at the end of a run or a time after it, as
its workflow says (workflows.files_kept_hours), and by an admin of the instance (web/settings/files.py).

A file goes only once nobody needs it: its run has ended, and the run that called it too, which takes the files it gave. By a
workflow's time, not by an admin, a run in UAT keeps its own for an hour at least, as the editor tries the next step with the
data of the last run, and none goes that an output pinned in the editor holds. It goes off the disk first, then its row says
when: one the disk does not let go is never said to be gone. The rows stay with their runs, which so say what they had."""
from __future__ import annotations

import dataclasses
import logging
import math
import time
from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from typing import Any, BinaryIO

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from ..files import DiskFileStore, FileRef
from ..models import Execution, PinnedStep, RunFile, Workflow, utcnow
from . import run_files
from .queue import FINISHED

log = logging.getLogger("flowyard.runs")
BATCH = 500
DAYS_RANGE = (1, 3650)  # nobody worked with them for
USED_AGAIN = timedelta(minutes=1)  # what is read time after time is said once in it
LAST_USED = func.coalesce(RunFile.last_used_at, RunFile.created_at)

Count = tuple[int, int]  # how many files, how many bytes
COUNTED = func.count(), func.coalesce(func.sum(RunFile.size), 0)  # a Count as asked for: PostgreSQL's sum is no int


def _of_runs(*columns: Any) -> Any:
    """A question about files, each with the run it is of."""
    return select(*columns).select_from(RunFile).join(Execution, Execution.id == RunFile.execution_id)


def may_go() -> Any:
    """Whether a file is there and nobody needs it; of RunFile and the Execution it is of."""
    calling = aliased(Execution)
    awaited = exists().where(calling.id == Execution.parent_execution_id, calling.status.not_in(FINISHED))
    return and_(RunFile.deleted_at.is_(None), Execution.status.in_(FINISHED), ~awaited)


def _delete(database: Any, files: DiskFileStore, which: Any, now: datetime, pinned: Collection[str] = ()) -> Count:
    """Delete the files that are `which` (a condition) and may go, but those `pinned`: BATCH at a time, no lock held while the
    disk works."""
    count, size, after = 0, 0, ""  # after: the last file looked at, as one that stays would be found again
    while True:
        with database.session() as db:
            found = db.execute(_of_runs(RunFile.id, RunFile.execution_id, RunFile.size)
                               .where(may_go(), which, RunFile.id > after).order_by(RunFile.id).limit(BATCH)).all()
        gone = [one for one in found if one.id not in pinned and _off_the_disk(files, one)]
        if gone:
            mark = update(RunFile).where(RunFile.id.in_([one.id for one in gone])).values(deleted_at=now) \
                .execution_options(synchronize_session=False)
            database.insist(lambda db, mark=mark: db.execute(mark))
        count, size = count + len(gone), size + sum(one.size for one in gone)
        if len(found) < BATCH:
            return count, size
        after = found[-1].id


def _off_the_disk(files: DiskFileStore, one: Any) -> bool:
    try:
        files.take_off(one.execution_id, one.id)
    except OSError:
        log.warning("a file of run %s could not be deleted", one.execution_id, exc_info=True)
        return False
    return True


def _pinned(database: Any, workflow_ids: Collection[int]) -> set[str]:
    """The files the pinned outputs of the workflows hold."""
    with database.session() as db:
        return run_files.ids_of(*db.scalars(select(PinnedStep.outputs).where(PinnedStep.workflow_id.in_(workflow_ids))))


def delete_due(database: Any, files: DiskFileStore, now: datetime) -> Count:
    """What is over the time of its workflow (the upkeep: runs/upkeep.py)."""
    with database.session() as db:
        times = db.execute(select(Workflow.id, Workflow.files_kept_hours).where(Workflow.files_kept_hours.is_not(None))).all()
    gone = [_delete(database, files, and_(Execution.workflow_id == workflow_id, _over(hours, now)), now,
                    _pinned(database, [workflow_id])) for workflow_id, hours in times]
    return sum(count for count, _size in gone), sum(size for _count, size in gone)


def _over(hours: int, now: datetime) -> Any:
    """Whether a run ended so many hours ago; one in UAT, an hour ago at least."""
    return or_(and_(Execution.environment == "production", Execution.finished_at <= now - timedelta(hours=hours)),
               Execution.finished_at <= now - timedelta(hours=max(1, hours)))


def after_a_run(database: Any, files: DiskFileStore, execution_id: int, now: datetime) -> Count:
    """What goes as soon as a run ends: its own files and those of the runs it called, of the workflows that say so. Never an
    error: the upkeep deletes them later."""
    try:
        with database.session() as db:
            found = db.execute(select(Execution.id, Execution.workflow_id).join(Workflow, Workflow.id == Execution.workflow_id).where(
                or_(Execution.id == execution_id, Execution.parent_execution_id == execution_id),
                Workflow.files_kept_hours == 0, Execution.environment == "production")).all()
        if not found:
            return 0, 0
        return _delete(database, files, Execution.id.in_([one.id for one in found]), now,
                       _pinned(database, {one.workflow_id for one in found}))
    except Exception:  # noqa: BLE001 - the run has ended as it did
        log.warning("the files of run %s could not be deleted", execution_id, exc_info=True)
        return 0, 0


def _counted(database: Any, which: Any) -> Count:
    with database.session() as db:
        count, size = db.execute(_of_runs(*COUNTED).where(may_go(), which)).one()
        return int(count), int(size)


def _unused(days: int, now: datetime) -> Any:
    return LAST_USED < now - timedelta(days=days)


def unused(database: Any, days: int, now: datetime) -> Count:
    """How many files, and how large, nobody has worked with for so many days."""
    return _counted(database, _unused(days, now))


def chosen(database: Any, ids: Collection[str]) -> Count:
    """How many of the files may go, and how large they are."""
    return _counted(database, RunFile.id.in_(list(ids)))


def delete_unused(database: Any, files: DiskFileStore, days: int, now: datetime) -> Count:
    return _delete(database, files, _unused(days, now), now)


def delete_chosen(database: Any, files: DiskFileStore, ids: Collection[str], now: datetime) -> Count:
    return _delete(database, files, RunFile.id.in_(list(ids)), now)


# Orders of the list, each with the row's own id last: a page never shows one of another
ORDERS = {"largest": (RunFile.size.desc(),), "oldest": (RunFile.created_at,), "unused": (LAST_USED,)}


@dataclasses.dataclass(frozen=True)
class Page:
    items: list[Any]  # rows of the file, its workflow's name, whether that is in the trash, and whether the file may go
    page: int
    pages: int
    total: int
    size: int  # of all of them, in bytes


def listed(db: Session, order: str, page: int, most: int) -> Page:
    """The files that are there, `most` a page (web/settings/files.py)."""
    there = RunFile.deleted_at.is_(None)
    total, size = db.execute(select(*COUNTED).select_from(RunFile).where(there)).one()
    pages = max(1, math.ceil(total / most))
    page = max(1, min(page, pages))
    found = db.execute(_of_runs(RunFile.id, RunFile.name, RunFile.mime, RunFile.size, RunFile.execution_id,
                                RunFile.created_at, RunFile.last_used_at, Workflow.name.label("workflow"),
                                Workflow.deleted_at.is_not(None).label("trashed"), may_go().label("may_go"))
                       .join(Workflow, Workflow.id == Execution.workflow_id).where(there)
                       .order_by(*ORDERS[order], RunFile.id).offset((page - 1) * most).limit(most)).all()
    return Page(list(found), page, pages, int(total), int(size))


def opener(database: Any, files: DiskFileStore, execution_id: int) -> Callable[[FileRef], BinaryIO]:
    """What opens a run's files for its steps, and notes that they were worked with: one read time after time, once in a
    while."""
    noted: dict[str, float] = {}

    def opened(ref: FileRef) -> BinaryIO:
        handle, now = files.open(execution_id, ref.id), time.monotonic()
        if ref.id not in noted or now - noted[ref.id] > USED_AGAIN.total_seconds():
            noted[ref.id] = now
            used(database, ref.id)
        return handle

    return opened


def used(database: Any, file_id: str) -> None:
    """Somebody works with a file: a step reads it, a person downloads it. Left out when the database is busy: nothing waits
    for it."""
    now = utcnow()
    not_just_said = or_(RunFile.last_used_at.is_(None), RunFile.last_used_at < now - USED_AGAIN)
    try:
        with database.quick_session() as db:
            db.execute(update(RunFile).where(RunFile.id == file_id, not_just_said)
                       .values(last_used_at=now).execution_options(synchronize_session=False))
    except SQLAlchemyError:
        log.debug("when a file was last worked with could not be kept", exc_info=True)
