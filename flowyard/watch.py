# SPDX-License-Identifier: AGPL-3.0-or-later
"""What of the instance is looked at every minute (plan 55; spec 2026-12-06; the owner, 6. 12.), its troubles told
through its notifications as the others are (notifications.events: once on a change, texts an admin may change):

- `disk`: the data folder, and the backups' folder when the backup schedule puts it elsewhere, running out of space:
  failing below either limit (10 % or 2 GB free), working again only above both plus a margin, so a disk at the edge
  does not send a message every few minutes. A folder that cannot be read is skipped (said in the log): a backups'
  folder on a disk not mounted is the backup task's failure to tell.
- `database`: a short probe (SELECT 1) timed every minute; failing after a number of slow probes in a row (2 s, 3 by
  default; a probe that cannot reach the database counts as slow), working again after as many quick ones.

- `store`: every ten minutes, a vault Flowyard signs in to with a token of its own: the token renewed before it ends, and
  one the vault takes no more told at once. A usual token lives for 32 days, and nobody heard of its end until every run
  that reads a credential there had failed (audit of 24. 12. 2026).
- `stuck`: every step whose run was ended without it and that is there still (runs/stuck.py; plan 98).

The limits are instance settings (Settings → Notifications, on the two events' cards). Nothing is looked at while the
database moves (maintenance)."""
from __future__ import annotations

import logging
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.orm import Session

from . import audit, backups, instance_settings, maintenance
from .i18n_keys import N_
from .models import NotificationState
from .notifications import events
from .projects import FieldProblem, Invalid
from .runs.stuck import Step
from .secret_box import SecretBox
from .secrets import connections
from .secrets.base import StoreFailed
from .whole_numbers import WHOLE_NUMBER

log = logging.getLogger("flowyard.watch")

GB = 1024 ** 3
DEFAULTS: dict[str, float] = {"disk_percent": 10.0, "disk_gb": 2.0, "db_seconds": 2.0, "db_probes": 3}
THRESHOLD_KEYS = {name: f"watch.{name}" for name in DEFAULTS}
MARGIN = {"disk_percent": 2.0, "disk_gb": 0.5}  # above the limits by this, a failing disk works again
INTERVAL_SECONDS = 60.0
VAULTS_SECONDS = 600.0
MOST_STUCK = 5  # workflows with a stuck step that are told of at once: one person may have many, and other notices would wait behind
KEY_PREFIX = "disk:"
MAX_KEY = 200  # notification_states.key


# The limits on each event's card (Settings → Notifications; plan 55, Task 2): (name, label, hint, lowest, highest,
# whole).
FIELDS: dict[str, tuple[tuple[str, str, str, float, float, bool], ...]] = {
    "disk": (("disk_percent", N_("Less free than (%)"), N_("1 to 50."), 1, 50, False),
             ("disk_gb", N_("Or less free than (GB)"), N_("0.1 to 10000."), 0.1, 10000, False)),
    "database": (("db_seconds", N_("A short query slower than (seconds)"), N_("0.1 to 60."), 0.1, 60, False),
                 ("db_probes", N_("So many times in a row"), N_("1 to 20, one query a minute."), 1, 20, True)),
}
NOT_A_LIMIT = N_("Enter a number from {low} to {high}.")
FULL_POOL = N_("All {size} connections to the database are in use.")  # plan 56


def shown(value: float) -> str:
    """A limit as a field shows it: 10, 2.5."""
    return f"{value:g}"


def _parsed(typed: str | None, low: float, high: float, whole: bool) -> float | None:
    """The typed limit (a decimal comma too), None for an empty one (the default); ValueError when it is no limit."""
    if typed is None or not typed.strip():
        return None
    value = float(typed.strip().replace(",", "."))
    if not low <= value <= high or (whole and not value.is_integer()):
        raise ValueError(typed)
    return value


def save_thresholds(db: Session, name: str, typed: dict[str, str | None], *, actor: Any, ip: str | None) -> None:
    """The limits of the event `name` from its card (an empty one: the default); Invalid names each wrong
    one, and nothing is saved then. A change is in the audit log."""
    problems, chosen = [], {}
    for field, _label, _hint, low, high, whole in FIELDS.get(name, ()):
        try:
            value = _parsed(typed.get(field), low, high, whole)
        except ValueError:
            problems.append(FieldProblem(field, WHOLE_NUMBER if whole else NOT_A_LIMIT,
                                         {"low": shown(low), "high": shown(high)}))
            continue
        chosen[field] = DEFAULTS[field] if value is None else value
    if problems:
        raise Invalid(problems)
    before = thresholds(db)
    for field, value in chosen.items():
        if value != before[field]:
            instance_settings.set(db, THRESHOLD_KEYS[field], shown(value))
            audit.record(db, "settings.changed", actor=actor, target_type="settings", target_id=THRESHOLD_KEYS[field],
                         details={"changes": {THRESHOLD_KEYS[field]: {"from": before[field], "to": value}}}, ip=ip)


def thresholds(db: Session) -> dict[str, float]:
    """The limits as saved, each its default when not saved or not a number."""
    found = {}
    for name, default in DEFAULTS.items():
        try:
            found[name] = float(instance_settings.get(db, THRESHOLD_KEYS[name]) or default)
        except ValueError:
            found[name] = default
    return found


def _gb(size: float) -> str:
    return f"{size / GB:.1f} GB"


def check_disk(path: Path, limits: dict[str, float], failing_before: bool,
               usage: Callable[[Any], Any] = shutil.disk_usage) -> tuple[bool, dict[str, str]]:
    """Whether the folder's disk has too little free space, and the event's values; OSError when it cannot be read."""
    found = usage(path)
    percent = found.free / found.total * 100 if found.total else 0.0
    margin = MARGIN if failing_before else {"disk_percent": 0.0, "disk_gb": 0.0}
    failing = (percent < limits["disk_percent"] + margin["disk_percent"]
               or found.free < (limits["disk_gb"] + margin["disk_gb"]) * GB)
    return failing, {"folder": str(path), "free": _gb(found.free), "size": _gb(found.total)}


def _key(path: Path) -> str:
    return (KEY_PREFIX + str(path))[:MAX_KEY]


class Watch:
    """The look every minute, in a thread of its own (started and stopped with the server)."""

    def __init__(self, database: Any, settings: Any, *, usage: Callable[[Any], Any] = shutil.disk_usage,
                 probe: Callable[[], float] | None = None, stuck: Callable[[], list[Step]] = list) -> None:
        self.database, self.settings, self.usage = database, settings, usage
        self.stuck = stuck  # what this server's workers left behind
        self.probe = probe or self._probe
        self.slow = self.quick = 0
        self.vaults_at = 0.0  # when the vaults' tokens are looked at again
        self.limits = dict(DEFAULTS)  # as read last: the probe runs with them when the database cannot be read
        self.stopped = threading.Event()
        self.thread: threading.Thread | None = None

    def _probe(self) -> float:
        started = time.monotonic()
        with self.database.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return time.monotonic() - started

    def folders(self, db: Session) -> list[Path]:
        data = Path(self.settings.data_dir).resolve()
        chosen = backups.folder_of(Path(self.settings.data_dir), backups.schedule(db)).resolve()
        return [data] if chosen == data or chosen.is_relative_to(data) else [data, chosen]

    def round(self) -> None:
        if maintenance.on():  # the database moves (plan 48): nothing is looked at
            return
        # The probe first, with the limits read last (review of plans 55-59, I4): a full pool or a database that
        # cannot be reached would fail the reading below too, and the trouble would never be told.
        self._database(self.limits)
        try:
            with self.database.session() as db:
                limits = thresholds(db)
                folders = self.folders(db)
                failing = {row.key: row.failing for row in db.scalars(
                    select(NotificationState).where(NotificationState.key.startswith(KEY_PREFIX)))}
                for gone in set(failing) - {_key(folder) for folder in folders}:
                    events.forget(db, gone)  # a folder no longer watched starts from nothing if it comes back
                self._tell_stuck(db)  # before the look at what is over: these are not, though nobody looked for a while
                events.look_again(db)
        except Exception as error:  # noqa: BLE001 - told by the probe; the disks wait for the next minute
            log.warning("the watch could not read its limits and folders: %s", error)
            return
        self.limits = limits
        for folder in folders:
            key = _key(folder)
            try:
                trouble, values = check_disk(folder, limits, failing.get(key, False), self.usage)
            except OSError as error:
                log.warning("the free space of %s cannot be read: %s", folder, error)
                continue
            events.record_apart("disk", key, trouble, values)
        if time.monotonic() >= self.vaults_at:
            self.vaults_at = time.monotonic() + VAULTS_SECONDS
            self._vaults()

    def _tell_stuck(self, db: Session) -> None:
        """One notice for a workflow, of its newest stuck step; the workflows that have one for the longest first."""
        newest = {step.workflow_id: step for step in self.stuck()}
        for step in list(newest.values())[:MOST_STUCK]:
            events.step_stuck(db, step.workflow_id, step.execution_id, step.name)

    def _vaults(self) -> None:
        with self.database.session() as db:
            box = SecretBox(self.settings.encryption_key)
            asked = [(store.id, store.name, connections.client(box, store)) for store in connections.list_stores(db)]
        for store_id, name, client in asked:
            if not client.renews:
                continue
            try:
                client.anew().keep_alive()
            except StoreFailed as failed:
                if failed.outage:
                    events.store_said(store_id, name, failed)
            else:
                events.store_said(store_id, name, None)

    def _database(self, limits: dict[str, float]) -> None:
        error: Any
        started = time.monotonic()
        try:
            seconds, error, failed = self.probe(), "", False
        except PoolTimeout:  # the probe waited in vain for a free connection (plan 56)
            error, failed = {"message": FULL_POOL, "values": {"size": self._pool_size()}}, True
        except Exception as problem:  # noqa: BLE001 - a database that cannot be reached is the trouble told
            error, failed = str(problem)[:300], True
        if failed:
            seconds = time.monotonic() - started  # how long it waited before it failed
            log.warning("the database did not answer the watch's probe within %.1f s: %s", seconds, error)
        slow = failed or seconds > limits["db_seconds"]
        self.slow, self.quick = (self.slow + 1, 0) if slow else (0, self.quick + 1)
        needed = max(1, int(limits["db_probes"]))
        values = {"seconds": f"{seconds:.1f}", "error": error}
        if self.slow >= needed:
            events.record_apart("database", "database", True, values)
        elif self.quick >= needed:
            events.record_apart("database", "database", False, values)

    def _pool_size(self) -> int:
        size = getattr(self.database.engine.pool, "size", None)
        return size() if callable(size) else 0

    def _loop(self) -> None:
        while not self.stopped.wait(INTERVAL_SECONDS):
            try:
                self.round()
            except Exception:  # noqa: BLE001 - the next minute tries again
                log.warning("the look at the instance failed", exc_info=True)

    def start(self) -> None:
        self.thread = threading.Thread(target=self._loop, name="flowyard-watch", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        if self.thread is not None and self.thread.is_alive():
            self.thread.join(10)
