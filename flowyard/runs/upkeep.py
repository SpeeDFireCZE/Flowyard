# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upkeep of old runs (design of runs, B9), a task of Settings → Tasks (plan 31): it deletes the
finished runs older than Settings → Runs keeps them (runs.keep_days) and, of each workflow, the oldest
finished runs past the number it keeps (runs.keep_per_workflow), BATCH at a time, each batch its own
transaction (the write lock is let go between them; review of plan 13, I4); a queued or running run
is never deleted. Their steps and file rows go with them (ON DELETE CASCADE), their files by the
sweep (flowyard.files). On SQLite the database is vacuumed in the night of the instance's time zone
(NIGHT_HOURS), once a night at most, only when runs were deleted since the last one (M6) and at best while none runs;
PostgreSQL never gets a VACUUM FULL here (it would lock the queue)."""
from __future__ import annotations

import itertools
import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, exists, func, or_, select, text
from sqlalchemy.orm import Session, aliased

from .. import insights, instance_settings
from . import file_cleaning, form_sends, run_files, webhook_tests
from .queue import FINISHED
from ..models import Execution, PinnedStep, RunFile, WebhookTest, Workflow, WorkflowDraft, WorkflowVersion

log = logging.getLogger("flowyard.runs")

BATCH = 500
VACUUM_KEY = "runs.last_vacuum"
VACUUM_DUE = "runs.vacuum_due"  # "1": runs were deleted since the last VACUUM
NIGHT_HOURS = range(1, 5)  # 01:00-04:59 in the instance's time zone
VACUUM_GAP = timedelta(hours=12)


def _in_batches(database: Any, which: Any) -> int:
    """Delete the finished runs that are `which` (a condition), the oldest first, BATCH at a time, each batch in its own
    transaction; how many."""
    gone, found = 0, select(Execution.id).where(Execution.status.in_(FINISHED), which).order_by(Execution.id).limit(BATCH)
    while True:
        with database.session() as db:
            ids = list(db.scalars(found))
            if ids:
                db.execute(delete(Execution).where(Execution.id.in_(ids), Execution.status.in_(FINISHED))
                           .execution_options(synchronize_session=False))
        gone += len(ids)
        if len(ids) < BATCH:
            return gone


# The runs the number kept per workflow counts: a debug run has rules of its own (plan 26)
RECORDED = Execution.debug.is_(False)


def delete_old(database: Any, now: datetime) -> int:
    """Delete the finished runs past what is kept; how many."""
    with database.session() as db:
        before = now - timedelta(days=instance_settings.run_keep_days(db))
        keep = instance_settings.run_keep_per_workflow(db)
        crowded = db.execute(select(Execution.workflow_id).where(Execution.status.in_(FINISHED), RECORDED)
                             .group_by(Execution.workflow_id).having(func.count() > keep)).scalars().all()
    gone = _in_batches(database, Execution.queued_at < before)
    for workflow_id in crowded:
        with database.session() as db:  # the oldest finished one that is still kept
            kept_from = db.execute(select(Execution.queued_at, Execution.id).where(
                Execution.workflow_id == workflow_id, Execution.status.in_(FINISHED), RECORDED)
                .order_by(Execution.queued_at.desc(), Execution.id.desc()).offset(keep - 1).limit(1)).first()
        if kept_from is None:
            continue
        older = or_(Execution.queued_at < kept_from.queued_at,
                    and_(Execution.queued_at == kept_from.queued_at, Execution.id < kept_from.id))
        gone += _in_batches(database, and_(Execution.workflow_id == workflow_id, RECORDED, older))
    return gone


def delete_old_versions(database: Any) -> None:
    """A workflow's versions past the last `runs.versions_kept` (plan 30; 0: all), never the newest, the one in UAT
    or production, nor one a run, a test listener or somebody's unsaved changes still name."""
    with database.session() as db:
        kept = instance_settings.versions_kept(db)
        if not kept:
            return
        crowded = list(db.scalars(select(WorkflowVersion.workflow_id).group_by(WorkflowVersion.workflow_id)
                                  .having(func.count() > kept)))
    for workflow_id in crowded:
        with database.session() as db:
            workflow = db.get(Workflow, workflow_id)
            if workflow is None:
                continue
            numbers = list(db.scalars(select(WorkflowVersion.number).where(WorkflowVersion.workflow_id == workflow_id)
                                      .order_by(WorkflowVersion.number.desc())))
            named = set(db.scalars(select(Execution.version_number).where(
                Execution.workflow_id == workflow_id, Execution.version_number.is_not(None)).distinct()))
            named |= set(db.scalars(select(WebhookTest.version_number).where(
                WebhookTest.workflow_id == workflow_id, WebhookTest.version_number.is_not(None))))
            named |= set(db.scalars(select(WorkflowDraft.base_version).where(WorkflowDraft.workflow_id == workflow_id)))
            in_use = {version.number for version in (workflow.uat_version, workflow.production_version) if version}
            keep = set(numbers[:kept]) | named | in_use
            old = [number for number in numbers if number not in keep]
            if old:
                db.execute(delete(WorkflowVersion).where(WorkflowVersion.workflow_id == workflow_id,
                                                         WorkflowVersion.number.in_(old)))


def _with_pinned_files(db: Session, *which: Any) -> set[int]:
    """The runs whose files the pinned outputs of the workflows `which` (conditions on PinnedStep) hold: such a run stays until
    they are unpinned, or a pinned file worked once (review of plan 90)."""
    pinned = run_files.ids_of(*db.scalars(select(PinnedStep.outputs).where(*which)))
    return {run_id for asked in itertools.batched(sorted(pinned), run_files.ASKED_AT_ONCE)
            for run_id in db.scalars(select(RunFile.execution_id).where(RunFile.id.in_(asked)))}


# A run that may still take data and files of an older one; one that waits for an answer has its copies since it began
MAY_TAKE = ("queued", "running")


def replace_debug(db: Session, execution_id: int) -> list[int]:
    """The person's older finished debug runs of the workflow, deleted once their newer debug run `execution_id`
    ended (plan 26): never while a debug run of theirs is queued or runs (MAY_TAKE). The ids deleted: their files go
    off the disk with them."""
    run = db.get(Execution, execution_id)
    if run is None or not run.debug or run.triggered_by is None:
        return []
    pending = aliased(Execution)
    is_one_pending = exists().where(pending.workflow_id == run.workflow_id, pending.triggered_by == run.triggered_by,
                                    pending.debug.is_(True), pending.status.in_(MAY_TAKE))
    # one statement: a run queued meanwhile stops it (review of plan 26, M6)
    return list(db.scalars(delete(Execution).where(
        Execution.workflow_id == run.workflow_id, Execution.triggered_by == run.triggered_by, Execution.debug.is_(True),
        Execution.id < run.id, Execution.status.in_(FINISHED), ~is_one_pending,
        Execution.id.not_in(_with_pinned_files(db, PinnedStep.workflow_id == run.workflow_id)))
        .returning(Execution.id).execution_options(synchronize_session=False)))


def delete_debug(database: Any) -> int:
    """The debug runs that are no one's any more: of a person who is gone, or older than a newer finished debug
    run of the same workflow and person while none of theirs is queued or runs (a crash between an end and its replace;
    plan 26), but those whose files are pinned. Those past the runs' keep days go with delete_old."""
    newer, pending = aliased(Execution), aliased(Execution)
    same = (lambda other: and_(other.workflow_id == Execution.workflow_id, other.triggered_by == Execution.triggered_by,
                               other.debug.is_(True)))
    replaced = exists().where(same(newer), newer.id > Execution.id, newer.status.in_(FINISHED))
    is_one_pending = exists().where(same(pending), pending.status.in_(MAY_TAKE))
    with database.session() as db:
        pinned = _with_pinned_files(db)
    return _in_batches(database, and_(Execution.debug.is_(True), Execution.id.not_in(pinned),
                                      or_(Execution.triggered_by.is_(None), and_(replaced, ~is_one_pending))))


def _vacuum(engine: Any) -> None:
    with engine.connect() as connection:
        connection.execution_options(isolation_level="AUTOCOMMIT").execute(text("VACUUM"))


def tidy(database: Any, files: Any, now: datetime) -> tuple[int, list[str]]:
    """One round of the upkeep: how many runs went, and the parts that failed."""
    gone, failed = 0, []
    try:
        gone = delete_old(database, now) + delete_debug(database)
        with database.session() as db:  # who listened for a test call (plan 18), forms' old sends (plan 29)
            webhook_tests.clear_expired(db, now)
            form_sends.forget_old(db, now)
        if gone:
            log.info("the upkeep of runs deleted %s old runs", gone)
        if gone and files is not None:
            with database.session() as db:
                files.sweep(db)
        if database.backend == "sqlite" and _vacuum_due(database, now, gone):
            _vacuum(database.engine)
            with database.session() as db:
                instance_settings.set(db, VACUUM_KEY, now.isoformat())
                instance_settings.set(db, VACUUM_DUE, "0")
    except Exception:  # noqa: BLE001 - the next round tries again
        log.warning("the upkeep of runs failed", exc_info=True)
        failed.append("runs")
    if files is not None:
        try:  # the files whose workflow keeps them for less than their runs (plan 90)
            count, size = file_cleaning.delete_due(database, files, now)
            if count:
                log.info("the upkeep of runs deleted %s files of runs, %s bytes", count, size)
        except Exception:  # noqa: BLE001 - the next round tries again
            log.warning("the files of runs over their time could not be deleted", exc_info=True)
            failed.append("files")
    try:  # a workflow's old versions (plan 30), apart (review of plan 30, M6)
        delete_old_versions(database)
    except Exception:  # noqa: BLE001 - the next round tries again
        log.warning("the upkeep of old versions failed", exc_info=True)
        failed.append("versions")
    try:  # old hours of the sums of insights into days (design of runs, B8), apart (review of plan 14, M4)
        insights.merge_old(database, now)
    except Exception:  # noqa: BLE001 - the next round tries again
        log.warning("the merge of old hours of insights failed", exc_info=True)
        failed.append("insights")
    return gone, failed


def _vacuum_due(database: Any, now: datetime, gone: int) -> bool:
    """Whether SQLite is vacuumed now. It holds the write lock for seconds (a run then waits: Database.insist), so not
    while a run goes on, but in the last hour of the night."""
    with database.session() as db:
        if gone:
            instance_settings.set(db, VACUUM_DUE, "1")
        last, hour = instance_settings.get(db, VACUUM_KEY), now.astimezone(instance_settings.time_zone(db)).hour
        return instance_settings.get(db, VACUUM_DUE) == "1" and hour in NIGHT_HOURS \
            and (last is None or now - datetime.fromisoformat(last) >= VACUUM_GAP) \
            and (hour == NIGHT_HOURS[-1]
                 or db.scalar(select(Execution.id).where(Execution.status == "running").limit(1)) is None)
