# SPDX-License-Identifier: AGPL-3.0-or-later
"""The instance's maintenance tasks (plan 30, Task 5; spec 2026-12-03 evening, §5): Settings → Tasks lists them with
their schedule, Run now, the last run, how it ended and what it said. One runs at a time across processes: a run
takes the task's lease in the database (a conditional UPDATE); a lease of a process that died ends by itself.

Plan 31: every maintenance job is a task (task_jobs), each with a schedule of its own (task_schedule): Backup's is
backups.schedule, the others' tasks.<name>.schedule."""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from . import audit, backups, instance_settings, maintenance, task_jobs
from .db import Database, added
from .i18n_keys import N_
from .models import MaintenanceTask, utcnow
from .projects import FieldProblem, Invalid
from .task_jobs import Tools
from .task_schedule import Schedule, last_slot, parse
from .updates import DAILY_KEY

log = logging.getLogger("flowyard.tasks")

LEASE = timedelta(hours=6)
TRY_AGAIN_SECONDS = (1, 5, 30)
FIRST_WAIT_SECONDS, INTERVAL_SECONDS = 30, 60
TASK_FAILED = N_("The task failed; see the log.")


@dataclass(frozen=True)
class Task:
    label: str
    description: str
    default: Schedule
    run: Callable[[Database, Any, Tools], tuple[str, dict[str, Any]]]


TASKS: dict[str, Task] = {
    "backup": Task(N_("Backup"), N_("A backup of the database, whole or not at all."), backups.DEFAULT,
                   task_jobs.backup),
    "runs_upkeep": Task(N_("Upkeep of runs"), N_("Old runs, debug runs and versions past their limits (Settings → "
                                                 "Runs), and what they leave behind."), task_jobs.HOURLY,
                        task_jobs.runs_upkeep),
    "trash": Task(N_("Empty the trash"), N_("What stayed in the trash longer than its days goes for good."),
                  task_jobs.HOURLY, task_jobs.empty_trash),
    "log_rotation": Task(N_("Rotate the logs"), N_("Puts the API log and the audit log aside when it is time (Settings → Log), "
                                                   "and deletes refused sign-ins older than 90 days. The application log "
                                                   "rotates by itself."), task_jobs.HOURLY, task_jobs.rotate_logs),
    # The check for updates (plan 43): its switch is Settings → Updates' Check daily (updates.DAILY_KEY)
    "update_check": Task(N_("Check for updates"), N_("Asks GitHub whether a new version is out; Settings → Updates "
                                                     "shows what it found."), Schedule(on=False, at="04:00", every="day"),
                         task_jobs.check_updates),
    # Accounts gone from LDAP (plan 47): daily, once switched on; nothing when LDAP is off
    "ldap_accounts": Task(N_("Accounts gone from LDAP"), N_("Deletes the LDAP accounts the directory no longer has, or "
                                                            "disables and marks those others rely on: with workflows, a "
                                                            "team project or a shared credential of their own."),
                          Schedule(on=False, at="05:00", every="day"),  # an admin switches it on (review of the
                          task_jobs.check_directory),                   # night, I3: it deletes accounts)
}


def _key(name: str) -> str:
    return f"tasks.{name}.schedule"


def schedule(db: Session, name: str) -> Schedule:
    """The task's schedule: Backup's of backups.py, the others' stored, or their default."""
    if name == "backup":
        return backups.schedule(db)
    found = instance_settings.stored(db, _key(name), TASKS[name].default)
    if name == "update_check":  # one switch with Settings → Updates (plan 43)
        found = replace(found, on=instance_settings.get(db, DAILY_KEY) == "1")
    return found


def _counted_from_now(db: Session, name: str) -> None:
    """A saved schedule's slots count from now: a task switched on at noon does not run for this morning's slot
    (review of plan 31, M16)."""
    row = db.get(MaintenanceTask, name)
    if row is None:
        db.add(MaintenanceTask(name=name, created_at=utcnow()))
    else:
        row.created_at = utcnow()


def save_schedule(db: Session, name: str, values: dict[str, str], *, actor: Any, ip: str | None) -> None:
    """Settings → Tasks: Invalid with each field's problem (Backup: also how many and where)."""
    if name == "backup":
        backups.save_schedule(db, values, actor=actor, ip=ip)
    else:
        problems: list[FieldProblem] = []
        chosen = Schedule(**parse(values, problems))
        if problems:
            raise Invalid(problems)
        instance_settings.set(db, _key(name), json.dumps(asdict(chosen)))
        if name == "update_check":  # the switch of Settings → Updates too (plan 43)
            instance_settings.set(db, DAILY_KEY, "1" if chosen.on else "0")
        audit.record(db, "tasks.schedule_changed", actor=actor, ip=ip, details={"task": name, **asdict(chosen)})
    _counted_from_now(db, name)


def _ensure(database: Database, name: str, now: datetime) -> None:
    with database.session() as db:
        if db.get(MaintenanceTask, name) is None:
            added(db, MaintenanceTask(name=name, created_at=now))  # or another process made it first


def claim(database: Database, name: str, owner: str, now: datetime) -> bool:
    """Take the task's lease, unless another run holds it."""
    _ensure(database, name, now)
    with database.session() as db:
        taken = db.execute(update(MaintenanceTask).where(
            MaintenanceTask.name == name,
            or_(MaintenanceTask.lease_until.is_(None), MaintenanceTask.lease_until < now))
            .values(lease_until=now + LEASE, lease_by=owner[:64], last_started_at=now))
        return taken.rowcount == 1


def finish(database: Database, name: str, owner: str, outcome: str, message: str, values: dict[str, Any]) -> None:
    """How the run ended, its lease given back; tried again while the database is away (a restart of it), else the
    lease would keep the task from running for hours."""
    for wait in TRY_AGAIN_SECONDS:
        try:
            return _write_end(database, name, owner, outcome, message, values)
        except SQLAlchemyError as error:
            log.warning("the end of the task %s could not be written, trying again in %s s: %s", name, wait, error)
            time.sleep(wait)
    _write_end(database, name, owner, outcome, message, values)


def _write_end(database: Database, name: str, owner: str, outcome: str, message: str, values: dict[str, Any]) -> None:
    with database.session() as db:
        db.execute(update(MaintenanceTask).where(MaintenanceTask.name == name, MaintenanceTask.lease_by == owner[:64])
                   .values(lease_until=None, lease_by=None, last_ended_at=utcnow(), outcome=outcome, message=message,
                           message_values=values))


def state(db: Session, name: str) -> dict[str, Any]:
    """How the task last ended and whether it runs; `cut`: the run after that never said how it ended (a restart)."""
    row = db.get(MaintenanceTask, name) or MaintenanceTask()  # not seen yet: nothing is known of it
    runs = row.lease_until is not None and row.lease_until > utcnow()
    cut = not runs and row.last_started_at is not None and (row.last_ended_at is None or row.last_ended_at < row.last_started_at)
    return {"running": runs, "cut": cut, "last_started_at": row.last_started_at, "last_ended_at": row.last_ended_at,
            "outcome": row.outcome, "message": row.message, "values": row.message_values or {}}


def running(db: Session) -> list[str]:
    """The names of the tasks that run now, for the page that waits for their end."""
    found = set(db.scalars(select(MaintenanceTask.name).where(MaintenanceTask.lease_until > utcnow())))
    return [name for name in TASKS if name in found]


def due(db: Session, name: str, now: datetime) -> bool:
    """Whether the task's last slot came after it last started (or, never run, after it was first seen)."""
    row = db.get(MaintenanceTask, name)
    chosen = schedule(db, name)
    if row is None or not chosen.on:
        return False
    slot = last_slot(chosen, now, instance_settings.time_zone(db))
    return slot is not None and slot > max(row.created_at, row.last_started_at or row.created_at)


def owner_here() -> str:
    """Who holds a lease: this host, process and thread."""
    return f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"


def release_own(database: Database, settings: Any) -> None:
    """At the start (review M1): the leases this host held, and the half-written backups, are of a process that is
    gone (Flowyard runs as one process; a restart replaces it). Another host's lease ends by itself."""
    with database.session() as db:
        db.execute(update(MaintenanceTask).where(MaintenanceTask.lease_by.startswith(f"{socket.gethostname()}:",
                                                                                    autoescape=True))
                   .values(lease_until=None, lease_by=None))
        folder = backups.folder_of(settings.data_dir, backups.schedule(db))
    for partial in folder.glob("flowyard-*.partial") if folder.is_dir() else ():
        partial.unlink(missing_ok=True)


def _execute(database: Database, settings: Any, name: str, owner: str, tools: Tools) -> bool:
    try:
        message, values = TASKS[name].run(database, settings, tools)
        outcome = "ok"
    except (backups.BackupFailed, task_jobs.JobFailed) as error:
        log.error("the task %s failed: %s", name, error)
        outcome, message, values = "failed", error.key, error.values
    except Exception:  # noqa: BLE001 - said on the page; the next slot tries again
        log.exception("the task %s failed", name)
        outcome, message, values = "failed", TASK_FAILED, {}
    finish(database, name, owner, outcome, message, values)
    from .notifications import events  # plan 31: told on a change (the owner: the instance's own troubles)

    events.record_apart("task", f"task:{name}", outcome != "ok",
                        {"task": {"message": TASKS[name].label}, "error": {"message": message, "values": values}})
    return outcome == "ok"


def run(database: Database, settings: Any, name: str, owner_id: str | None = None, tools: Tools | None = None) -> bool:
    """Run the task here and now, unless it runs elsewhere; whether it ran."""
    owner = owner_id or owner_here()
    if not claim(database, name, owner, utcnow()):
        return False
    _execute(database, settings, name, owner, tools or Tools())
    return True


def start_now(database: Database, settings: Any, name: str, tools: Tools | None = None, wait: float = 0) -> bool:
    """Run now (Settings): the lease taken here, the work in a thread of its own, for whose end this waits so many seconds;
    False while it runs."""
    owner = owner_here()
    if not claim(database, name, owner, utcnow()):
        return False
    thread = threading.Thread(target=_execute, args=(database, settings, name, owner, replace(tools or Tools(), by_hand=True)),
                              name=f"flowyard-task-{name}", daemon=True)
    thread.start()
    thread.join(wait)
    return True


class TaskRunner:
    """Runs each task when its schedule says (a look every minute)."""

    def __init__(self, database: Database, settings: Any, tools: Tools | None = None) -> None:
        self.database, self.settings, self.tools = database, settings, tools or Tools()
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="flowyard-tasks", daemon=True)

    def _round(self, now: datetime) -> None:
        if maintenance.on():  # the database moves (plan 48): no task starts
            return
        for name in TASKS:
            try:
                _ensure(self.database, name, now)
                with self.database.session() as db:
                    if not due(db, name, now):
                        continue
                run(self.database, self.settings, name, tools=self.tools)
            except Exception as error:  # noqa: BLE001 - the next round tries again
                if not self.database.away.tells(error):
                    log.warning("the task %s could not be started", name, exc_info=True)

    def _loop(self) -> None:
        wait = FIRST_WAIT_SECONDS
        while not self.stopped.wait(wait):
            self._round(utcnow())
            wait = INTERVAL_SECONDS

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(10)
