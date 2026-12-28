# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rotation of the three logs (Settings → Log → Rotation; plan 88; the owner, 26. 12. 2026: each at so many MB or days,
so many older ones kept, to be downloaded): the log is put aside and a new one begins.

The application log does it by itself, as a line is written (applog.py). The API's log and the audit are in the database:
once an hour the task Rotate the logs writes what is to go into a file of the data folder (logs/api, logs/audit), the lines
of the log's download, and deletes those rows.

Nothing is lost on the way. The file has all that the rows had, unmasked as the application log's (its download is masked).
It is written beside its place and gets its name once it is whole; that name is in the database before; the rows deleted are
those whose numbers stand in the file. What a server that ended in between left is finished at the next look.

Each rotation deletes the oldest of the older logs, so nobody may cause one: the days count from the last one, not from one
line with an old time; a refused sign-in, which any stranger writes, is never put aside (it goes after 90 days, audit.py);
and at its size the audit log goes once a day at most.

What still waits to be sent on (logship) stays."""
from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Text, and_, cast, delete, func, or_, select, true
from sqlalchemy.orm import Session

from . import api_log, applog, audit, audit_log, instance_settings, logship
from .applog import LogFile
from .db import Database
from .insights import midnight
from .key_change import on_the_disk
from .models import ApiRequest, AuditEvent, LogFeed, User
from .projects import FieldProblem, Invalid
from .task_schedule import number

try:
    import fcntl
except ImportError:  # Windows (dbmigrate.py)
    fcntl = None  # type: ignore[assignment]

KEYS = {"app": "log.rotation", "api": "log.rotation.api", "audit": "log.rotation.audit"}  # each log and its setting
UNITS = {"mb": (1, 100), "days": (1, 365)}
BACKUPS = (0, 100)
MB = 2**20
AT_ONCE = 500  # rows read, or deleted, in one transaction
SAMPLE = 1000  # the newest rows: the others are taken to be as long
WAITS = timedelta(days=30)  # for its target, a request with an API key: a program writes as many as it likes
STAMP = "%Y%m%d-%H%M%S"
LOCK = ".rotation.lock"
ROTATED = "log.rotated"


@dataclass(frozen=True)
class Rotation:
    """When a log is put aside, and how many older ones are kept."""
    at: int | None  # so many MB or days (None: never)
    unit: str  # of UNITS
    backups: int

    def __str__(self) -> str:
        """As the audit log has it."""
        if self.at is None:
            return "never"
        if self.unit == "mb":
            return f"{self.at} MB"
        return f"{self.at} days" if self.at > 1 else f"{self.at} day"


# The API's log was kept for 30 days before it rotated: twice 15 are no more
DEFAULTS = {"app": Rotation(applog.DEFAULT_MAX_MB, "mb", applog.DEFAULT_BACKUPS), "api": Rotation(15, "days", 1),
            "audit": Rotation(None, "days", 12)}


@dataclass(frozen=True)
class Asked:
    """Who wants a log rotated now."""
    actor_id: int
    ip: str | None


# --- the setting ------------------------------------------------------------------------------------------------------

def load(db: Session, name: str) -> Rotation:
    return instance_settings.stored(db, KEYS[name], DEFAULTS[name])


def save(db: Session, name: str, typed: dict[str, str], *, actor: Any, ip: str | None) -> bool:
    """Settings → Log → Rotation: whether anything changed; Invalid with each field's problem."""
    problems: list[FieldProblem] = []
    unit = typed.get("unit") if typed.get("unit") in UNITS else DEFAULTS[name].unit
    at = typed.get("at", "").strip()
    never = not at and name != "app"  # whose file would grow without end
    chosen = Rotation(None if never else number(at, "at", UNITS[unit], problems), unit,
                      number(typed.get("backups", ""), "backups", BACKUPS, problems))
    if problems:
        raise Invalid(problems)
    before = load(db, name)
    if chosen == before:
        return False
    instance_settings.set(db, KEYS[name], json.dumps(asdict(chosen)))
    changes = {what: {"from": was, "to": now} for what, was, now in (
        ("rotates_at", str(before), str(chosen)), ("older_kept", before.backups, chosen.backups)) if was != now}
    if changes:  # another unit of no number changes nothing
        audit.record(db, "log.rotation_changed", actor=actor, ip=ip, details={"log": name, "changes": changes})
    return True


def follow(db: Session) -> None:
    """This server's application log rotates as it is chosen, from its next line on; by days, also at the size no file of it
    may be over."""
    chosen = load(db, "app")
    max_mb, days = (UNITS["mb"][1], chosen.at) if chosen.unit == "days" else (chosen.at, None)
    applog.apply_rotation(max_mb, chosen.backups, days)


# --- the files --------------------------------------------------------------------------------------------------------

def _folder(settings: Any, name: str) -> Path:
    return applog.log_dir(settings) / name


def _put_aside_at(name: str, file: str) -> datetime | None:
    """When the older log `file` was put aside, as its name says; None for what is none."""
    said = re.fullmatch(rf"{re.escape(name)}-([0-9]{{8}}-[0-9]{{6}})\.txt", file)
    try:
        return datetime.strptime(said[1], STAMP).replace(tzinfo=UTC) if said else None
    except ValueError:
        return None


def path_of(settings: Any, name: str, file: str) -> Path | None:
    """The older log called `file`; None for anything else (never a path)."""
    path = _folder(settings, name) / file
    return path if _put_aside_at(name, file) and path.is_file() and not path.is_symlink() else None


def older(settings: Any, name: str) -> list[LogFile]:
    """The older logs of the API's log or of the audit, the newest first."""
    found = []
    for path in sorted(_folder(settings, name).glob("*.txt"), reverse=True):
        with contextlib.suppress(FileNotFoundError):  # a rotation deletes it just now
            if path_of(settings, name, path.name):
                there = path.stat()
                found.append(LogFile(path.name, there.st_size, datetime.fromtimestamp(there.st_mtime, UTC)))
    return found


def _next_file(settings: Any, name: str, now: datetime) -> str:
    """Its name says when, and is after those there: they are kept in that order, also where a clock was set back."""
    there = older(settings, name)
    if there:
        now = max(now, _put_aside_at(name, there[0].name) + timedelta(seconds=1))
    return f"{name}-{now.astimezone(UTC):{STAMP}}.txt"


def prune(settings: Any, name: str, keep: int) -> None:
    for one in older(settings, name)[keep:]:
        (_folder(settings, name) / one.name).unlink(missing_ok=True)


def text_line(values: Iterable[str]) -> bytes:
    """A line of a log as text: its values with a tab between them, each on one line."""
    return ("\t".join(" ".join(value.replace("\t", " ").splitlines()) for value in values) + "\n").encode()


# --- the two logs of the database -------------------------------------------------------------------------------------

def _length(*columns: Any) -> Any:
    """About how many letters a row takes in the file: these columns, and the times, numbers and names beside them."""
    return sum((func.coalesce(func.length(cast(column, Text)), 0) for column in columns), start=60)


@dataclass(frozen=True)
class Stored:
    table: Any
    columns: tuple[str, ...]  # the first line of the file; the last column is the row's number
    read: Callable[[Session, Sequence[int]], list[Any]]
    line: Callable[[Any], tuple[str, ...]]
    length: Any
    rotates: Any = true()  # which rows are ever put aside
    says_more: Any = true()  # and which of them are more than the word of the last rotation


STORED = {
    "api": Stored(ApiRequest, api_log.COLUMNS, api_log.by_number, api_log.line_of,
                  _length(ApiRequest.key_name, ApiRequest.path, ApiRequest.client_ip)),
    "audit": Stored(AuditEvent, audit_log.COLUMNS, audit_log.by_number, audit_log.line_of,
                    _length(AuditEvent.action, AuditEvent.actor_email, AuditEvent.target_id, AuditEvent.ip, AuditEvent.details),
                    AuditEvent.action.not_in(audit.REFUSED_SIGN_INS), AuditEvent.action != ROTATED)}


def size(db: Session, name: str, goes: Any = None) -> int:
    """About how many bytes of the log, or of these rows, there would be in a file."""
    stored = STORED[name]
    goes = stored.rotates if goes is None else goes
    count = db.scalar(select(func.count()).select_from(stored.table).where(goes)) or 0
    newest = db.scalars(select(stored.length).where(goes).order_by(stored.table.id.desc()).limit(SAMPLE)).all()
    return round(count * sum(newest) / len(newest)) if newest else 0


def _may_go(db: Session, name: str, now: datetime) -> Any:
    """Which rows may be put aside now, as a condition: not what still waits to be sent on."""
    stored, feed = STORED[name], db.get(LogFeed, name) if logship.load(db, name).on else None
    if feed is None:
        return stored.rotates
    table = stored.table
    sent = and_(table.id <= feed.after_id, table.id.not_in(feed.left))
    return and_(stored.rotates, or_(sent, table.at < now - WAITS) if name == "api" else sent)


def _last_key(name: str) -> str:
    return f"{KEYS[name]}.last"


def _last(db: Session, name: str, now: datetime) -> datetime | None:
    """When the log was put aside last; None before the first time, and where a clock was ahead then."""
    kept = instance_settings.get(db, _last_key(name))
    last = datetime.fromisoformat(kept) if kept else None
    return last if last is not None and last <= now else None


def _due(db: Session, name: str, now: datetime, asked: Asked | None) -> Any:
    """What is to be put aside now, as a condition; None when it is not the time or nothing is there."""
    stored, goes, chosen = STORED[name], _may_go(db, name, now), load(db, name)
    began = db.scalar(select(func.min(stored.table.at)).where(goes, stored.says_more))
    if began is None:
        return None
    if asked:
        return goes
    if not chosen.at:
        return None
    zone, last = instance_settings.time_zone(db), _last(db, name, now)
    today = now.astimezone(zone).date()
    if chosen.unit == "mb":
        if name == "audit" and last is not None and last.astimezone(zone).date() == today:
            return None
        return goes if size(db, name, goes) >= chosen.at * MB else None
    if last is not None:
        began = max(began, last)
    if (today - began.astimezone(zone).date()).days < chosen.at:
        return None
    return and_(goes, stored.table.at < midnight(today, zone))


@contextlib.contextmanager
def _alone(settings: Any) -> Iterator[None]:
    """Nobody else rotates in this data folder meanwhile: of two files made in one second the second would take the place of
    the first. The task's lease is the database's, and a start takes back that of its host's name."""
    path = applog.log_dir(settings) / LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if fcntl is not None:
            with contextlib.suppress(OSError):  # not every file system locks: the lease alone then
                fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)  # gives the lock back


def rotate(database: Database, settings: Any, name: str, now: datetime, asked: Asked | None = None) -> int:
    """The log put aside when it is due, or `asked` for: how many of its lines. What an earlier look left unfinished is
    finished first."""
    with _alone(settings):
        count = _finish(database, settings, name)
        with database.session() as db:
            goes, keep = _due(db, name, now, asked), load(db, name).backups
        if goes is not None:
            file = _next_file(settings, name, now)
            _put_into(_folder(settings, name) / f"{file}.partial", database, name, goes)
            _pending_set(database, name, {"file": file, "at": now.isoformat(), "asked": asdict(asked) if asked else None})
            count += _finish(database, settings, name)
        prune(settings, name, keep)
    return count


def _put_into(path: Path, database: Database, name: str, goes: Any) -> None:
    """These rows of the log into a file."""
    stored = STORED[name]
    with database.session() as db:
        last = db.scalar(select(func.max(stored.table.id)))  # more is written meanwhile: it has an end
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    _write(path, itertools.chain([stored.columns], _lines(database, name, and_(goes, stored.table.id <= last))))


def _lines(database: Database, name: str, goes: Any) -> Iterator[tuple[str, ...]]:
    """The lines of these rows, the oldest first."""
    stored, last = STORED[name], 0
    ids = select(stored.table.id).where(goes).order_by(stored.table.id).limit(AT_ONCE)
    while True:
        with database.session() as db:
            numbers = db.scalars(ids.where(stored.table.id > last)).all()
            lines = [stored.line(one) for one in stored.read(db, numbers)]
        if not numbers:
            return
        yield from lines
        last = numbers[-1]


def _write(path: Path, lines: Iterable[tuple[str, ...]]) -> None:
    """The lines in a file that is on the disk for sure; what cannot be written leaves none."""
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as file:
            file.writelines(map(text_line, lines))
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


# --- a file that is whole, and its rows -------------------------------------------------------------------------------

def _pending_key(name: str) -> str:
    return f"{KEYS[name]}.pending"


def _pending_set(database: Database, name: str, pending: dict[str, Any]) -> None:
    with database.session() as db:
        instance_settings.set(db, _pending_key(name), json.dumps(pending))


def _finish(database: Database, settings: Any, name: str) -> int:
    """The file that waits for it gets its name, and the rows it has go: how many."""
    folder = _folder(settings, name)
    with database.session() as db:
        waits, keep = instance_settings.get(db, _pending_key(name)), load(db, name).backups
    if waits is None:
        for stray in folder.glob("*.partial"):  # of a server that ended as it wrote it
            stray.unlink(missing_ok=True)
        return 0
    pending = json.loads(waits)
    path, partial = folder / pending["file"], folder / f"{pending['file']}.partial"
    if partial.exists():
        os.replace(partial, path)
    if not path.exists():  # the data folder is another one now: the rows stay for the next file
        _noted(database, name)
        return 0
    on_the_disk(folder)  # the name too, before a row goes
    rows = 0
    for numbers in _numbers_of(path):
        _delete(database, name, numbers)
        rows += len(numbers)
    _noted(database, name, pending, {"log": name, "rows": rows, **({"file": path.name} if keep else {})})
    return rows


def _numbers_of(path: Path) -> Iterator[list[int]]:
    """The numbers its lines end with; not of a torn one, whose number may be cut too."""
    with path.open("rb") as file:
        ends = (line[:-1].rpartition(b"\t")[2] for line in file if line.endswith(b"\n"))
        for some in itertools.batched(filter(bytes.isdigit, ends), AT_ONCE):
            yield [int(one) for one in some]


def _delete(database: Database, name: str, numbers: list[int]) -> None:
    table = STORED[name].table
    with database.session() as db:
        db.execute(delete(table).where(table.id.in_(numbers)).execution_options(synchronize_session=False))


def _noted(database: Database, name: str, done: dict[str, Any] | None = None, details: dict[str, Any] | None = None) -> None:
    """Nothing waits any more. Of what was `done`: when, and in the audit who wanted it and its `details`."""
    with database.session() as db:
        instance_settings.remove(db, _pending_key(name))
        if done is not None:
            instance_settings.set(db, _last_key(name), done["at"])
            asked = done["asked"] or {"actor_id": None, "ip": None}
            actor = db.get(User, asked["actor_id"]) if asked["actor_id"] else None
            audit.record(db, ROTATED, actor=actor, ip=asked["ip"], details=details)
