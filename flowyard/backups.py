# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backups of the database (plan 30, Task 5; spec 2026-12-03 evening, §5; the owner, 3. 12.: configurable when, how
often, how many and where; restore through manage.py and Settings).

A backup is a file of the database (backup_engines) named flowyard-<UTC time>.sqlite or .pgdump, written as .partial and
renamed when whole, mode 600, with <name>.json beside it: the database, the schema's revision, the encryption key's
id, when and why it was made. A restore refuses a backup of another key, another database or a newer Flowyard, makes a
backup of what is there first, and writes the backup into the live database; the caller migrates it (the server at
its start, manage.py restore). From Settings a restore is asked for (a file in the data folder) and done by the next
start, before anything opens the database."""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import tarfile
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from alembic.runtime.migration import MigrationContext
from sqlalchemy import delete, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from . import __version__, audit, dbmigrate, instance_settings, key_change
from .backup_engines import UNREADABLE, BackupFailed, pg_dump, pg_restore, sqlite_dump, sqlite_restore
from .db import Database
from .i18n_keys import N_
from .models import MaintenanceTask, PasswordLink, UserSession, utcnow
from .projects import FieldProblem, Invalid
from .secret_box import SecretBox
from .task_schedule import Schedule, number, parse

log = logging.getLogger("flowyard.backups")

SCHEDULE_KEY = "backups.schedule"
LAST_RESTORE_KEY = "backups.last_restore"
PENDING_FILE = "restore-pending.json"
FETCHED = "backups-fetched"  # a backup brought back from its place, decrypted, until the restore is done (plan 77)
RESULT_FILE = "restore-result.json"  # how the start's restore ended, until the migrated database records it
KEEP_RANGE = (1, 1000)
SUFFIXES = {"sqlite": ".sqlite", "postgresql": ".pgdump"}
NAME = re.compile(r"flowyard-\d{8}-\d{6}(?:-\d{1,3})?\.(?:sqlite|pgdump)")

MADE = N_("Made {name}.")
BAD_FOLDER = N_("Enter a full path of a folder, or leave it empty for the data folder.")
FOLDER_IN_FLOWYARD = N_("Choose a folder outside Flowyard's own files.")
FOLDER_NOT_WRITABLE = N_("Flowyard cannot write into this folder: {problem}")
FOLDER_SHARED = N_("Everybody on the server can put files into this folder. Choose one of Flowyard's own.")
NOT_A_BACKUP = N_("This is not a backup of Flowyard.")
OTHER_KEY = N_("The backup was made with another encryption key (key id {theirs}, this instance has {ours}): its "
               "secrets could not be read. Put that key into the data folder as encryption_key.{theirs}, then restore it.")
OTHER_DATABASE = N_("The backup is of {theirs}, this instance uses {ours}.")
NEWER_FLOWYARD = N_("The backup was made by a newer Flowyard (revision {revision}). Update Flowyard first.")
RESTORE_FAILED = N_("The restore failed; see the log.")


class RestoreRefused(BackupFailed):
    """A backup that must not be restored here; nothing was changed."""


DEFAULT = Schedule(on=True, at="03:00", every="day", keep=7, folder="")


@dataclass(frozen=True)
class Backup:
    path: Path
    meta: dict[str, Any]

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def meta_path(self) -> Path:
        return meta_path(self.path)


def meta_path(path: Path) -> Path:
    return path.with_name(path.name + ".json")


def files_path(path: Path) -> Path:
    """The runs' files of a backup (plan 41): a tar of files/ of the data folder, beside it."""
    return path.with_name(path.name + ".files.tar")


def _pack_files(root: Path, into: Path) -> None:
    """files/ into a tar: its folders and regular files by their path inside it, never a link (`dereference`: a file
    two runs share is there twice). Runs go on meanwhile: a file still being written (.part) is left out, and one that
    goes before its turn too."""
    with tarfile.open(into, "w", dereference=True) as packed:
        for path in sorted(root.rglob("*")) if root.is_dir() else ():
            if path.is_symlink() or not (path.is_file() or path.is_dir()) or path.suffix == ".part":
                continue
            with contextlib.suppress(FileNotFoundError):
                packed.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)


def _check_files(path: Path) -> None:
    """RestoreRefused unless every member of the files' tar is a folder or a file inside files/."""
    try:
        with tarfile.open(path, "r:") as packed:
            for member in packed.getmembers():
                parts = Path(member.name).parts
                if not (member.isfile() or member.isdir()) or member.name.startswith("/") or ".." in parts \
                        or not parts:
                    raise RestoreRefused(NOT_A_BACKUP)
    except (tarfile.TarError, OSError):
        raise RestoreRefused(NOT_A_BACKUP) from None


def _unpack_files(data_dir: Path, path: Path) -> None:
    """The backup's files unpacked beside files/ (files.restoring), before the database is written back: a disk too
    full to hold them stops the restore with nothing changed (review of the night, I4)."""
    coming = data_dir / "files.restoring"
    shutil.rmtree(coming, ignore_errors=True)
    coming.mkdir(mode=0o700)
    try:
        with tarfile.open(path, "r:") as packed:
            packed.extractall(coming, filter="data")
    except BaseException:
        shutil.rmtree(coming, ignore_errors=True)
        raise


def _swap_files(data_dir: Path) -> None:
    """files.restoring in place of files/ (the old ones are in the backup made before the restore)."""
    live, coming, gone = data_dir / "files", data_dir / "files.restoring", data_dir / "files.replaced"
    shutil.rmtree(gone, ignore_errors=True)
    if live.exists():
        live.rename(gone)
    coming.rename(live)
    shutil.rmtree(gone, ignore_errors=True)


def schedule(db: Session) -> Schedule:
    return instance_settings.stored(db, SCHEDULE_KEY, DEFAULT)


def _folder_problem(folder: str) -> tuple[str, dict[str, Any]] | None:
    if not folder:
        return None
    path = Path(folder)
    if "\0" in folder or len(folder) > 1000 or not path.is_absolute():
        return BAD_FOLDER, {}
    if path.resolve().is_relative_to(Path(__file__).resolve().parent):  # its pages and static files (review M8)
        return FOLDER_IN_FLOWYARD, {}
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as error:
        return FOLDER_NOT_WRITABLE, {"problem": error.strerror or str(error)}
    if not os.access(path, os.W_OK | os.X_OK):
        return FOLDER_NOT_WRITABLE, {"problem": "permission denied"}
    # a folder everybody may write into (/tmp, a shared one): a file put there under a backup's name counts in the
    # upkeep and for the backup before a migration (security audit of 12. 12.; with or without the sticky bit)
    if path.stat().st_mode & 0o002:
        return FOLDER_SHARED, {}
    return None


def save_schedule(db: Session, values: dict[str, str], *, actor: Any, ip: str | None) -> None:
    """Settings → Tasks: when, how often, how many and where; Invalid with each field's problem."""
    problems: list[FieldProblem] = []
    common = parse(values, problems)
    keep = number(values.get("keep", ""), "keep", KEEP_RANGE, problems)
    folder = values.get("folder", "").strip()
    # last, as it makes the folder: never for a form refused anyway (review M8)
    if not problems and (problem := _folder_problem(folder)) is not None:
        problems.append(FieldProblem("folder", *problem))
    if problems:
        raise Invalid(problems)
    chosen = Schedule(**common, keep=keep, folder=folder, files=values.get("files") == "1")
    instance_settings.set(db, SCHEDULE_KEY, json.dumps(asdict(chosen)))
    audit.record(db, "backups.schedule_changed", actor=actor, ip=ip, details=asdict(chosen))


def folder_of(data_dir: Path, chosen: Schedule) -> Path:
    return Path(chosen.folder) if chosen.folder else data_dir / "backups"


def _private(path: Path, content: bytes = b"") -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(descriptor, content)
    finally:
        os.close(descriptor)


def _new_path(folder: Path, dialect: str, now: datetime) -> Path:
    stem = f"flowyard-{now:%Y%m%d-%H%M%S}"
    for count in range(1, 1000):
        path = folder / f"{stem}{'' if count == 1 else f'-{count}'}{SUFFIXES[dialect]}"
        if not any(candidate.exists() for candidate in (path, meta_path(path), path.with_name(path.name + ".partial"))):
            return path
    raise BackupFailed(N_("Too many backups in one second."))


def make(settings: Any, database: Database, *, kind: str, folder: Path | None = None,
         files: bool | None = None) -> Backup:
    """A backup of the database into the folder of the schedule (or `folder`), whole or not at all; with the runs'
    files beside it when the schedule says so (or `files`; plan 41)."""
    try:
        if folder is None or files is None:
            with database.session() as db:
                chosen = schedule(db)
            folder = folder_of(settings.data_dir, chosen) if folder is None else folder
            files = chosen.files if files is None else files
        recorded, _encrypted = instance_settings.encryption_key_status(database)
        with database.engine.connect() as connection:
            revision = MigrationContext.configure(connection).get_current_revision()
    except SQLAlchemyError as error:  # a damaged database: said in words (review M3)
        raise BackupFailed(UNREADABLE, {"output": str(error.orig or error)[:300]}) from None
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    dialect, now = database.engine.dialect.name, utcnow()
    path = _new_path(folder, dialect, now)
    partial, meta_partial = path.with_name(path.name + ".partial"), path.with_name(path.name + ".json.partial")
    files_partial = path.with_name(path.name + ".files.tar.partial")
    meta = {"format": 1, "database": dialect, "revision": revision, "kind": kind, "made_at": now.isoformat(),
            "key_id": recorded or SecretBox.key_id(settings.encryption_key), "flowyard": __version__}
    try:
        _private(partial)
        if dialect == "sqlite":
            sqlite_dump(settings.database_url, partial)
        else:
            pg_dump(database.engine, settings.database_url, partial)
        meta["size"] = partial.stat().st_size
        if files:
            _private(files_partial)
            _pack_files(settings.data_dir / "files", files_partial)
            meta["files"], meta["files_size"] = True, files_partial.stat().st_size
        _private(meta_partial, json.dumps(meta, indent=1).encode())
        os.replace(partial, path)
        if files:
            os.replace(files_partial, files_path(path))
        os.replace(meta_partial, meta_path(path))
    finally:
        partial.unlink(missing_ok=True)
        meta_partial.unlink(missing_ok=True)
        files_partial.unlink(missing_ok=True)
    log.info("backup %s made (%s, %s bytes)", path, kind, meta["size"])
    return Backup(path, meta)


def read(path: Path) -> Backup:
    if not NAME.fullmatch(path.name):  # the name first, nothing read before (CodeQL review of 7./8. 12.)
        raise RestoreRefused(NOT_A_BACKUP)
    try:
        meta = json.loads(meta_path(path).read_text())
    except (OSError, ValueError):
        raise RestoreRefused(NOT_A_BACKUP) from None
    if not path.is_file() or not isinstance(meta, dict):
        raise RestoreRefused(NOT_A_BACKUP)
    return Backup(path, meta)


def listing(folder: Path) -> list[Backup]:
    """The backups of a folder, the newest first."""
    found = []
    for path in folder.glob("flowyard-*") if folder.is_dir() else ():
        with contextlib.suppress(RestoreRefused):  # its .json, or a file of others
            found.append(read(path))
    return sorted(found, key=lambda one: (str(one.meta.get("made_at", "")), one.path.stat().st_mtime_ns), reverse=True)


def find(folder: Path, name: str) -> Backup:
    if not NAME.fullmatch(name):
        raise RestoreRefused(NOT_A_BACKUP)
    return read(folder / name)


def remove(backup: Backup) -> None:
    """A backup's files deleted (one sent to its place: plan 77)."""
    backup.path.unlink(missing_ok=True)
    backup.meta_path.unlink(missing_ok=True)
    files_path(backup.path).unlink(missing_ok=True)


def prune(folder: Path, keep: int) -> int:
    """The backups past the newest `keep` deleted; how many."""
    old = listing(folder)[keep:]
    for backup in old:
        remove(backup)
    return len(old)


def check(settings: Any, database: Database, backup: Backup) -> None:
    ours, theirs = database.engine.dialect.name, backup.meta.get("database")
    if theirs != ours:
        raise RestoreRefused(OTHER_DATABASE, {"theirs": str(theirs), "ours": ours})
    key = SecretBox.key_id(settings.encryption_key)
    # what a kept key wrote may come back: the next start writes it with the one in use (key_change)
    if backup.meta.get("key_id") not in (key, *key_change.kept_keys(settings.data_dir)):
        raise RestoreRefused(OTHER_KEY, {"theirs": str(backup.meta.get("key_id")), "ours": key})
    if not dbmigrate.is_known_revision(backup.meta.get("revision")):
        raise RestoreRefused(NEWER_FLOWYARD, {"revision": str(backup.meta.get("revision"))})


def _write_back(settings: Any, database: Database, backup: Backup, *, set_aside_damaged: bool = False) -> None:
    if database.engine.dialect.name == "sqlite":
        sqlite_restore(settings.database_url, backup.path, set_aside_damaged=set_aside_damaged)
    else:
        pg_restore(database.engine, settings.database_url, backup.path)


def archive(backup: Backup) -> Path:
    """The backup and what it says of itself in one file to download (review I1); the caller deletes it."""
    descriptor, name = tempfile.mkstemp(prefix="flowyard-download-", suffix=".tar")
    os.close(descriptor)
    paths = [backup.path, backup.meta_path]
    if files_path(backup.path).exists():  # the runs' files, when it has them (plan 41)
        paths.append(files_path(backup.path))
    try:
        with tarfile.open(name, "w") as packed:
            for path in paths:
                packed.add(path, arcname=path.name, recursive=False)
    except BaseException:
        os.unlink(name)
        raise
    return Path(name)


def _unpack(path: Path, into: Path) -> Path:
    """A downloaded archive's backup, written into `into`: its two files only, by their own names."""
    try:
        with tarfile.open(path, "r:") as packed:
            members = packed.getmembers()
            names = sorted(member.name for member in members)
            if len(members) not in (2, 3) or not all(member.isfile() for member in members) \
                    or not NAME.fullmatch(names[0]) or names[-1] != names[0] + ".json" \
                    or (len(members) == 3 and names[1] != names[0] + ".files.tar"):
                raise RestoreRefused(NOT_A_BACKUP)
            for member in members:
                source = packed.extractfile(member)
                with source, (into / member.name).open("wb") as target:
                    shutil.copyfileobj(source, target)
    except (tarfile.TarError, OSError):
        raise RestoreRefused(NOT_A_BACKUP) from None
    return into / names[0]


def _nothing_there(settings: Any) -> bool:
    """A new server's database, without a table yet: nothing to back up (a damaged one is no such: make() says so)."""
    try:
        return dbmigrate.current_revision(settings.database_url) is None
    except SQLAlchemyError:
        return False


def restore(settings: Any, path: Path, *, backup_first: bool = True) -> Backup | None:
    """The backup at `path` (or a downloaded archive of one) into the live database, after a backup of what is
    there into the folder of the schedule (returned); the schema is the backup's until migrated. RestoreRefused
    (nothing changed) or BackupFailed (the database as it was: the restore is one transaction).
    backup_first=False (manage.py) is for a live database that cannot be read any more."""
    with tempfile.TemporaryDirectory(prefix="flowyard-unpack-") as work:
        backup = read(_unpack(path, Path(work)) if path.suffix == ".tar" else path)
        with_files = bool(backup.meta.get("files"))
        if with_files:  # its files whole and inside files/, before anything changes (plan 41)
            if not files_path(backup.path).is_file():
                raise RestoreRefused(NOT_A_BACKUP)
            _check_files(files_path(backup.path))
        with Database(settings.database_url) as database:
            check(settings, database, backup)
            before = make(settings, database, kind="before-restore", files=True if with_files else None) \
                if backup_first and not _nothing_there(settings) else None
            if with_files:
                _unpack_files(settings.data_dir, files_path(backup.path))
            database.engine.dispose()
            try:
                _write_back(settings, database, backup, set_aside_damaged=not backup_first)
            except BaseException:
                shutil.rmtree(settings.data_dir / "files.restoring", ignore_errors=True)
                raise
        if with_files:
            _swap_files(settings.data_dir)
    log.warning("the database was restored from %s (what was there is in %s)", path.name,
                before.name if before else "no backup")
    return before


def _recent(backup: Backup) -> bool:
    try:
        return utcnow() - datetime.fromisoformat(str(backup.meta.get("made_at"))) < timedelta(hours=1)
    except ValueError:
        return False


def before_migration(settings: Any) -> Backup | None:
    """Plan 31: a backup of a database with data before it is migrated from another revision, once per starting
    revision (a restart loop fills no disk). One that fails is said in the log, and the migration goes on: refusing
    would keep the server down."""
    try:
        current = dbmigrate.current_revision(settings.database_url)
        if not current or current == dbmigrate.head_revision() or not dbmigrate.is_known_revision(current):
            return None  # empty, migrated already, or of a newer Flowyard (the migration refuses that)
        with Database(settings.database_url) as database:
            with database.session() as db:
                folder = folder_of(settings.data_dir, schedule(db))
            if any(one.meta.get("revision") == current and (one.meta.get("kind") == "before-migration" or _recent(one))
                   for one in listing(folder)):
                return None  # once per revision; an update's backup of an hour ago is that one (review I5)
            made = make(settings, database, kind="before-migration", folder=folder)
    except Exception as error:  # noqa: BLE001 - said, and the migration goes on
        log.warning("no backup before the migration: %s", error)
        return None
    log.info("backup %s made before migrating from revision %s", made.name, current)
    return made


def restorable(settings: Any, database: Database, folder: Path, name: str) -> Backup:
    """The backup `name` of the folder, if it may be restored here; else RestoreRefused."""
    backup = find(folder, name)
    check(settings, database, backup)
    return backup


def ask_restore(settings: Any, backup: Backup) -> None:
    """Settings: the next start restores it (apply_pending). The last thing its request does: one that ended in an error
    after this restored at some later start, with what was made since."""
    marker = settings.data_dir / PENDING_FILE
    marker.unlink(missing_ok=True)
    _private(marker, json.dumps({"path": str(backup.path)}).encode())


def apply_pending(settings: Any) -> dict[str, Any] | None:
    """At the start, before the database is opened: the restore Settings asked for, once. While the database does
    not answer the request waits for the next start; otherwise it is deleted first (a restore that fails does not
    come back at every start), and how it ended is kept in the data folder until record_applied (review M4)."""
    marker = settings.data_dir / PENDING_FILE
    if not marker.exists():
        shutil.rmtree(settings.data_dir / FETCHED, ignore_errors=True)  # of a server that ended in the middle of one
        return None
    if dbmigrate.connection_error(settings.database_url) is not None:
        log.warning("a restore waits for the database to answer")
        return None
    try:
        path = Path(json.loads(marker.read_text())["path"])
    except (OSError, ValueError, KeyError, TypeError):
        marker.unlink(missing_ok=True)
        return None
    marker.unlink(missing_ok=True)
    ended: dict[str, Any] = {"name": path.name, "at": utcnow().isoformat()}
    try:
        restore(settings, path)
        ended["outcome"] = "ok"
    except BackupFailed as error:
        log.error("the restore of %s was not done: %s", path.name, error)
        ended.update(outcome="failed", message=error.key, values=error.values)
    except Exception:  # noqa: BLE001 - the server starts on the database as it is (the restore is one transaction)
        log.exception("the restore of %s failed", path.name)
        ended.update(outcome="failed", message=RESTORE_FAILED, values={})
    shutil.rmtree(settings.data_dir / FETCHED, ignore_errors=True)
    result = settings.data_dir / RESULT_FILE
    result.unlink(missing_ok=True)
    _private(result, json.dumps(ended).encode())
    return ended


def record_applied(database: Database, data_dir: Path) -> None:
    """After the start's migration: how the restore of apply_pending ended, recorded once."""
    result = data_dir / RESULT_FILE
    try:
        ended = json.loads(result.read_text())
    except (OSError, ValueError):
        return
    record_restore(database, ended)
    result.unlink(missing_ok=True)


def record_restore(database: Database, ended: dict[str, Any]) -> None:
    """How a restore ended, for Settings → Tasks and the audit log; the leases the restored database brought along are let
    go (review M1), and so are its sessions and password links: those ended since the backup worked again, an intruder's
    too (audit of 24. 12. 2026)."""
    with database.session() as db:
        instance_settings.set(db, LAST_RESTORE_KEY, json.dumps(ended))
        audit.record(db, "backups.restored" if ended["outcome"] == "ok" else "backups.restore_failed",
                     details={"backup": ended["name"]})
        db.execute(update(MaintenanceTask).values(lease_until=None, lease_by=None))
        if ended["outcome"] == "ok":
            db.execute(delete(UserSession))
            db.execute(delete(PasswordLink))
