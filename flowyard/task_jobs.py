# SPDX-License-Identifier: AGPL-3.0-or-later
"""What each maintenance task does (plan 31, Task 1; spec 2026-12-04 tasks and notifications, §1): Backup (plan 30),
the upkeep of runs and the trash (their threads before) and the rotation of the logs. Each says what it did: an English
text key and its values; a part that failed fails it."""
from __future__ import annotations

import dataclasses
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from . import audit, backups, log_rotation, trash
from .db import Database
from .i18n_keys import N_
from .models import utcnow
from .runs import upkeep
from .task_schedule import Schedule

RUNS_DELETED = N_("{count} old runs deleted.")
TRASH_EMPTIED = N_("{count} deleted for good.")
LINES_PUT_ASIDE = N_("{count} lines put aside.")
PARTS_FAILED = N_("Not all of it was done ({parts}); see the log.")

HOURLY = Schedule(on=True, at="00:00", every="hours", hours=1)
log = logging.getLogger("flowyard.tasks")


@dataclass(frozen=True)
class Tools:
    """What some tasks need from the server: the files of runs and the box of secrets; the logs that are to rotate now,
    whoever asked for it (Settings → Log); and whether a person started the task (a backup says why it was made)."""
    files: Any = None
    box: Any = None
    asked: Mapping[str, log_rotation.Asked] = field(default_factory=dict)
    by_hand: bool = False


def _counted(key: str, count: int, failed: list[str]) -> tuple[str, dict[str, Any]]:
    if failed:  # some of the work is done: the parts that failed are in the log
        raise JobFailed(PARTS_FAILED, {"parts": ", ".join(failed)})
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
    kind = "manual" if tools.by_hand else "scheduled"
    if place is None:
        made = backups.make(settings, database, kind=kind)
        backups.prune(backups.folder_of(settings.data_dir, chosen), chosen.keep)
        return backups.MADE, {"name": made.name}
    here = settings.data_dir / "backups"
    made = backups.make(settings, database, kind=kind, folder=here)
    try:
        backup_remote.send(place, made, secret)
    except PlaceFailed as failed:
        why = i18n.translate_with(failed.message, None, **failed.values)
        raise JobFailed(backup_remote.KEPT_HERE, {"name": made.name, "why": why}) from None
    else:
        backups.remove(made)  # it is there: no copy here
    finally:  # those that could not be sent, and those before an update or a migration, which always stay here
        backups.prune(here, chosen.keep)
    try:
        backup_remote.keep(place, chosen.keep)
    except PlaceFailed as failed:  # sent, but the old ones stay there (code review of 1.2.0, M2)
        why = i18n.translate_with(failed.message, None, **failed.values)
        raise JobFailed(backup_remote.NOT_PRUNED, {"name": made.name, "why": why}) from None
    return backups.MADE, {"name": made.name}


def runs_upkeep(database: Database, _settings: Any, tools: Tools) -> tuple[str, dict[str, Any]]:
    gone, failed = upkeep.tidy(database, tools.files, utcnow())
    return _counted(RUNS_DELETED, gone, failed)


def empty_trash(database: Database, _settings: Any, tools: Tools) -> tuple[str, dict[str, Any]]:
    gone, failed = trash.empty(database, tools.files, tools.box)
    return _counted(TRASH_EMPTIED, gone, failed)


def rotate_logs(database: Database, settings: Any, tools: Tools) -> tuple[str, dict[str, Any]]:
    counts, failed, now = {}, [], utcnow()
    with database.session() as db:
        audit.prune_sign_ins(db, now)
    for name in log_rotation.STORED:
        try:
            counts[name] = log_rotation.rotate(database, settings, name, now, tools.asked.get(name))
        except Exception:  # noqa: BLE001 - said on the page; the other one goes on
            log.exception("the %s log could not be put aside", name)
            failed.append(name)
    key, said = _counted(LINES_PUT_ASIDE, sum(counts.values()), failed)
    return key, {**said, **counts}  # those of each log for Rotate now (web/settings/log_rotation.py)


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
    return directory_check.LEFT if report.left else directory_check.CHECKED, dataclasses.asdict(report)
