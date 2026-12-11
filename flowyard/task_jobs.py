# SPDX-License-Identifier: AGPL-3.0-or-later
"""What each maintenance task does (plan 31, Task 1; spec 2026-12-04 tasks and notifications, §1): Backup (plan 30),
the upkeep of runs and the trash (their threads before), the API log's old rows (the write before) and a new log
file at a time of day. Each says what it did: an English text key and its values; a part that failed fails it."""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any

from . import api_log, applog, backups, trash
from .db import Database
from .i18n_keys import N_
from .models import utcnow
from .runs import upkeep
from .task_schedule import Schedule

RUNS_DELETED = N_("{count} old runs deleted.")
TRASH_EMPTIED = N_("{count} deleted for good.")
API_ROWS_DELETED = N_("{count} old API requests deleted.")
LOG_ROTATED = N_("A new log file was started.")
NO_LOG_FILE = N_("Flowyard writes no log file here.")
PARTS_FAILED = N_("Not all of it was done ({parts}); see the log.")

HOURLY = Schedule(on=True, at="00:00", every="hours", hours=1)


@dataclass(frozen=True)
class Tools:
    """What some tasks need from the server: the files of runs and the box of secrets."""
    files: Any = None
    box: Any = None


class PartsFailed(backups.BackupFailed):
    """A task that did some of its work: the parts that failed are in the log."""


def _counted(key: str, count: int, failed: list[str]) -> tuple[str, dict[str, Any]]:
    if failed:
        raise PartsFailed(PARTS_FAILED, {"parts": ", ".join(failed)})
    return key, {"count": count}


def backup(database: Database, settings: Any, tools: Tools) -> tuple[str, dict[str, Any]]:
    """A backup into the folder, or into the place the admin chose (plan 77): made in the data folder, sent, kept
    there by Backups kept, and deleted here; one that could not be sent stays here, said."""
    from . import backup_remote, i18n
    from .backup_places import PlaceFailed

    with database.session() as db:
        chosen = backups.schedule(db)
        place = backup_remote.place_of(db, tools.box) if tools.box is not None else None
        secret = backup_remote.password(db, tools.box) if place is not None else ""
    if place is None:
        made = backups.make(settings, database, kind="scheduled")
        backups.prune(backups.folder_of(settings.data_dir, chosen), chosen.keep)
        return backups.MADE, {"name": made.name}
    here = settings.data_dir / "backups"
    made = backups.make(settings, database, kind="scheduled", folder=here)
    try:
        backup_remote.send(place, made, secret)
    except PlaceFailed as failed:
        backups.prune(here, chosen.keep)
        why = i18n.translate_with(failed.message, None, **failed.values)
        raise JobFailed(backup_remote.KEPT_HERE, {"name": made.name, "why": why}) from None
    backups.remove(made)  # it is there: no copy here
    try:
        backup_remote.keep(place, chosen.keep)
    except PlaceFailed as failed:  # sent, but the old ones stay there (code review of 1.2.0, M2)
        why = i18n.translate_with(failed.message, None, **failed.values)
        raise JobFailed(backup_remote.NOT_PRUNED, {"name": made.name, "why": why}) from None
    return backups.MADE, {"name": made.name}


def runs_upkeep(database: Database, _settings: Any, tools: Tools) -> tuple[str, dict[str, Any]]:
    gone, failed = upkeep.Upkeep(database, tools.files)._round(utcnow())
    return _counted(RUNS_DELETED, gone, failed)


def empty_trash(database: Database, _settings: Any, tools: Tools) -> tuple[str, dict[str, Any]]:
    gone, failed = trash.TrashCleaner(database, tools.files, tools.box)._round()
    return _counted(TRASH_EMPTIED, gone, failed)


def old_api_requests(database: Database, _settings: Any, _tools: Tools) -> tuple[str, dict[str, Any]]:
    with database.session() as db:
        return API_ROWS_DELETED, {"count": api_log.prune(db, utcnow())}


class JobFailed(Exception):
    """A job that did not succeed, said in words: an English text key and its values (shown translated)."""

    def __init__(self, key: str, values: dict[str, Any] | None = None) -> None:
        self.key, self.values = key, values or {}
        super().__init__(key)


def check_updates(database: Database, _settings: Any, _tools: Tools) -> tuple[str, dict[str, Any]]:
    """Settings → Tasks → Check for updates (plan 43): what GitHub says now, stored for Settings → Updates."""
    from . import updates

    with database.session() as db:
        result = updates.check(db, actor=None)
    if result.status == "error":
        raise JobFailed(result.message, result.values)
    return result.message, result.values


def check_directory(database: Database, settings: Any, tools: Tools) -> tuple[str, dict[str, Any]]:
    """Settings → Tasks → Accounts gone from LDAP (plan 47; directory_check.py)."""
    from . import directory_check
    from .auth import ldap
    from .auth import settings as auth_settings

    with database.session() as db:
        if settings.ldap_demo_file is None and not auth_settings.load_ldap(db).enabled:
            return directory_check.LDAP_OFF, {}
        report = directory_check.run(db, ldap.directory_for(db, settings, tools.box))
    return directory_check.CHECKED, dataclasses.asdict(report)


def rotate_log(_database: Database, _settings: Any, _tools: Tools) -> tuple[str, dict[str, Any]]:
    handler = applog.current_handler()
    if handler is None:
        return NO_LOG_FILE, {}
    handler.acquire()  # a line written meanwhile goes to the old file or the new one, never to a closed one
    try:
        handler.doRollover()
    finally:
        handler.release()
    return LOG_ROTATED, {}
