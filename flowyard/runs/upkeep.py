# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upkeep of old runs (design of runs, B9): a thread of the server that, every hour, deletes the
finished runs older than Settings → Runs keeps them (runs.keep_days) and, of each workflow, the oldest
finished runs past the number it keeps (runs.keep_per_workflow), BATCH at a time, each batch its own
transaction (the write lock is let go between them; review of plan 13, I4); a queued or running run
is never deleted. Their steps and file rows go with them (ON DELETE CASCADE), their files by the
sweep (flowyard.files). On SQLite the database is vacuumed in the night of the instance's time zone
(NIGHT_HOURS), once a night at most and only when runs were deleted since the last one (M6);
PostgreSQL never gets a VACUUM FULL here (it would lock the queue)."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, exists, func, or_, select, text
from sqlalchemy.orm import Session, aliased

from .. import insights, instance_settings
from . import form_sends, webhook_tests
from ..models import Execution, WebhookTest, Workflow, WorkflowVersion

log = logging.getLogger("flowyard.runs")

BATCH = 500
FINISHED = ("success", "error", "canceled")
VACUUM_KEY = "runs.last_vacuum"
VACUUM_DUE = "runs.vacuum_due"  # "1": runs were deleted since the last VACUUM
NIGHT_HOURS = range(1, 5)  # 01:00-04:59 in the instance's time zone
VACUUM_GAP = timedelta(hours=12)


def _in_batches(database: Any, which: Any) -> int:
    """Delete the runs `which(db)` selects (ids), BATCH at a time, each batch in its own transaction;
    how many."""
    gone = 0
    while True:
        with database.session() as db:
            ids = list(db.scalars(which(db).limit(BATCH)))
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
    gone = _in_batches(database, lambda db: select(Execution.id).where(
        Execution.status.in_(FINISHED), Execution.queued_at < before).order_by(Execution.id))
    for workflow_id in crowded:
        with database.session() as db:  # the oldest finished one that is still kept
            kept_from = db.execute(select(Execution.queued_at, Execution.id).where(
                Execution.workflow_id == workflow_id, Execution.status.in_(FINISHED), RECORDED)
                .order_by(Execution.queued_at.desc(), Execution.id.desc()).offset(keep - 1).limit(1)).first()
        if kept_from is None:
            continue
        older = or_(Execution.queued_at < kept_from.queued_at,
                    and_(Execution.queued_at == kept_from.queued_at, Execution.id < kept_from.id))
        gone += _in_batches(database, lambda db, workflow_id=workflow_id, older=older: select(Execution.id).where(
            Execution.workflow_id == workflow_id, Execution.status.in_(FINISHED), RECORDED, older).order_by(Execution.id))
    return gone


def delete_old_versions(database: Any) -> int:
    """A workflow's versions past the last `runs.versions_kept` (plan 30; 0: all), never the newest, the one in UAT
    or production, nor one a run or a test listener still names; how many went."""
    gone = 0
    with database.session() as db:
        kept = instance_settings.versions_kept(db)
        if not kept:
            return 0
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
            in_use = {version.number for version in (workflow.uat_version, workflow.production_version) if version}
            keep = set(numbers[:kept]) | named | in_use
            old = [number for number in numbers if number not in keep]
            if old:
                gone += db.execute(delete(WorkflowVersion).where(WorkflowVersion.workflow_id == workflow_id,
                                                                 WorkflowVersion.number.in_(old))).rowcount or 0
    return gone


def replace_debug(db: Session, execution_id: int) -> list[int]:
    """The person's older finished debug runs of the workflow, deleted once their newer debug run `execution_id`
    ended (plan 26): never while a debug run of theirs still waits or runs (it may take data and files from
    them). The ids deleted: their files go off the disk with them."""
    run = db.get(Execution, execution_id)
    if run is None or not run.debug or run.triggered_by is None:
        return []
    pending = aliased(Execution)
    waiting = exists().where(pending.workflow_id == run.workflow_id, pending.triggered_by == run.triggered_by,
                             pending.debug.is_(True), pending.status.not_in(FINISHED))
    # one statement: a run queued meanwhile stops it (review of plan 26, M6)
    return list(db.scalars(delete(Execution).where(
        Execution.workflow_id == run.workflow_id, Execution.triggered_by == run.triggered_by, Execution.debug.is_(True),
        Execution.id < run.id, Execution.status.in_(FINISHED), ~waiting)
        .returning(Execution.id).execution_options(synchronize_session=False)))


def delete_debug(database: Any) -> int:
    """The debug runs that are no one's any more: of a person who is gone, or older than a newer finished debug
    run of the same workflow and person while none of theirs waits (a crash between an end and its replace;
    plan 26). Those past the runs' keep days go with delete_old."""
    newer, pending = aliased(Execution), aliased(Execution)
    same = (lambda other: and_(other.workflow_id == Execution.workflow_id, other.triggered_by == Execution.triggered_by,
                               other.debug.is_(True)))
    replaced = exists().where(same(newer), newer.id > Execution.id, newer.status.in_(FINISHED))
    waiting = exists().where(same(pending), pending.status.not_in(FINISHED))
    return _in_batches(database, lambda db: select(Execution.id).where(
        Execution.debug.is_(True), Execution.status.in_(FINISHED),
        or_(Execution.triggered_by.is_(None), and_(replaced, ~waiting))).order_by(Execution.id))


def _vacuum(engine: Any) -> None:
    with engine.connect() as connection:
        connection.execution_options(isolation_level="AUTOCOMMIT").execute(text("VACUUM"))


class Upkeep:
    """The upkeep of runs, one round at a time: Settings → Tasks runs it (plan 31; a thread of its own before)."""

    def __init__(self, database: Any, files: Any) -> None:
        self.database, self.files = database, files

    def _round(self, now: datetime) -> tuple[int, list[str]]:
        """One round (Settings → Tasks: Upkeep of runs, plan 31): how many runs went, and the parts that failed."""
        gone, failed = 0, []
        try:
            gone = delete_old(self.database, now) + delete_debug(self.database)
            with self.database.session() as db:  # who listened for a test call (plan 18), forms' old sends (plan 29)
                webhook_tests.clear_expired(db, now)
                form_sends.forget_old(db, now)
            if gone:
                log.info("the upkeep of runs deleted %s old runs", gone)
            if gone and self.files is not None:
                with self.database.session() as db:
                    self.files.sweep(db)
            if self.database.engine.dialect.name == "sqlite" and self._vacuum_due(now, gone):
                _vacuum(self.database.engine)
        except Exception:  # noqa: BLE001 - the next round tries again
            log.warning("the upkeep of runs failed", exc_info=True)
            failed.append("runs")
        try:  # a workflow's old versions (plan 30), apart (review of plan 30, M6)
            delete_old_versions(self.database)
        except Exception:  # noqa: BLE001 - the next round tries again
            log.warning("the upkeep of old versions failed", exc_info=True)
            failed.append("versions")
        try:  # old hours of the sums of insights into days (design of runs, B8), apart (review of plan 14, M4)
            insights.merge_old(self.database, now)
        except Exception:  # noqa: BLE001 - the next round tries again
            log.warning("the merge of old hours of insights failed", exc_info=True)
            failed.append("insights")
        return gone, failed

    def _vacuum_due(self, now: datetime, gone: int) -> bool:
        """Whether SQLite is vacuumed now (marked done when it is)."""
        with self.database.session() as db:
            if gone:
                instance_settings.set(db, VACUUM_DUE, "1")
            last = instance_settings.get(db, VACUUM_KEY)
            due = instance_settings.get(db, VACUUM_DUE) == "1" \
                and now.astimezone(instance_settings.time_zone(db)).hour in NIGHT_HOURS \
                and (last is None or now - datetime.fromisoformat(last) >= VACUUM_GAP)
            if due:
                instance_settings.set(db, VACUUM_KEY, now.isoformat())
                instance_settings.set(db, VACUUM_DUE, "0")
            return due
