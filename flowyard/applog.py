# SPDX-License-Identifier: AGPL-3.0-or-later
"""The application log: a file under the data folder that Settings → Log reads and offers to
download.

Taken over from the owner's Jellyscope (jellyscope/applog.py, same author) and cut to what
Flowyard needs: one file of its own, rotated by size (Flowyard has no task scheduler yet), read
from the end, secrets hidden when reading.

- The file is {FLOWYARD_DATA_DIR}/logs/flowyard.log, UTF-8, the folder 700 and the files 600. It
  takes what the root logger gets (Flowyard's own messages at INFO, any library's warnings) and
  uvicorn's error log, which does not reach the root (attach_server_logs, once uvicorn has set
  up its loggers). uvicorn's access log stays out: its lines carry query strings; on the console
  they go without them (_NoQuery).
- The HTTP clients are held at WARNING: at INFO they log whole addresses, tokens included.
- When the file cannot be made the application runs on and says so on the console: the log is
  an aid, not a condition of running.
- Secrets are hidden when the log is read, not when it is written: masking while writing would
  read the database for every line, and logging while reading the database could loop. Hidden
  are the values Flowyard knows (known_secrets) and whatever looks like a password, a token or a
  key (_PATTERNS).
"""
from __future__ import annotations

import dataclasses
import json
import datetime as dt
import logging
import os
import re
import sys
from collections.abc import Iterator, Sequence
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import make_url

from .config import Settings

OWN_NAME = "flowyard.log"
FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
LINE_CHOICES = (100, 200, 500, 1000, 2000)


# Every character str.splitlines() ends a line at, written as its escape (review of the audit, 5: a form feed or
# U+2028 started a line of its own on the Log page as a line feed did)
_BREAKERS = {ord(char): char.encode("unicode_escape").decode("ascii")
             for char in "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"}


class OneLine(logging.Formatter):
    """A record's message on one line (audit of 5. 12., operations I1): a line break in what somebody sent (a path,
    a name, a provider's answer) never starts a line that reads as another record. A traceback keeps its lines."""

    def formatMessage(self, record: logging.LogRecord) -> str:  # noqa: N802 - logging's name
        return super().formatMessage(record).translate(_BREAKERS)


DEFAULT_LINES = 200
LEVELS = ("ERROR", "WARNING", "INFO")
DEFAULT_MAX_MB = 10
DEFAULT_BACKUPS = 5
MASK = "***"
QUIET_LOGGERS = ("httpx", "httpcore")
SERVER_LOGGER = "uvicorn.error"

_NAME = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*\.log$")
_BACKUP = re.compile(r"^([A-Za-z0-9_-][A-Za-z0-9_.-]*\.log)\.(\d{1,3})$")


@dataclasses.dataclass(frozen=True)
class LogFile:
    name: str
    size_bytes: int
    saved_at: dt.datetime | None = None  # backups: when the file was put aside


@dataclasses.dataclass(frozen=True)
class LogLine:
    text: str
    level: str  # "ERROR", "WARNING", "INFO", ... or "" for a line without one (a traceback)


class _PrivateFileHandler(RotatingFileHandler):
    """A rotating file that only its owner may read, whatever the umask. With no older files to
    keep it starts the file anew at its size (the standard handler would never rotate then and
    the file would grow without end), and after a rotation no older file beyond the count stays."""

    def _open(self) -> Any:
        descriptor = os.open(self.baseFilename, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        os.chmod(self.baseFilename, 0o600)
        return os.fdopen(descriptor, "a", encoding=self.encoding)

    def doRollover(self) -> None:
        if self.backupCount > 0:
            super().doRollover()
        else:
            if self.stream:
                self.stream.close()
                self.stream = None  # type: ignore[assignment]
            os.truncate(self.baseFilename, 0)
            self.stream = self._open()
        _delete_backups_beyond(Path(self.baseFilename), self.backupCount)


class _ConsoleHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """stderr as it is when a line is written (not when the handler was made)."""

    @property  # type: ignore[override]
    def stream(self) -> Any:
        return sys.stderr

    @stream.setter
    def stream(self, _value: Any) -> None:
        pass


def _delete_backups_beyond(path: Path, keep: int) -> None:
    for backup in path.parent.glob(f"{path.name}.*"):
        match = _BACKUP.match(backup.name)
        if match and match[1] == path.name and int(match[2]) > keep:
            try:
                backup.unlink()
            except OSError:
                pass


_handler: _PrivateFileHandler | None = None
# Warnings and errors also go to the console (stderr), as they did before the file: with a handler
# on the root logger Python's last resort, which printed them, is no longer used.
_console: logging.Handler | None = None


def log_dir(settings: Settings) -> Path:
    return settings.data_dir / "logs"


def current_handler() -> RotatingFileHandler | None:
    return _handler


def setup(settings: Settings) -> Path | None:
    """Write the log to {data}/logs/flowyard.log from now on; the file, or None when it cannot be
    made (said on stderr). A second call for the same file changes nothing; for another file
    (another instance in the same process, as the tests make) the log moves there."""
    global _handler
    path = log_dir(settings) / OWN_NAME
    if _handler is not None:
        if Path(_handler.baseFilename) == path:
            return path
        shutdown()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        handler = _PrivateFileHandler(path, maxBytes=DEFAULT_MAX_MB * 1024 * 1024, backupCount=DEFAULT_BACKUPS,
                                      encoding="utf-8")
    except OSError as error:
        print(f"Flowyard could not create its log file {path}: {error}. It runs on without it.", file=sys.stderr)
        return None
    handler.setFormatter(OneLine(FORMAT))
    handler.setLevel(logging.INFO)
    logging.getLogger().addHandler(handler)
    global _console
    _console = _ConsoleHandler()
    _console.addFilter(lambda record: getattr(record, "console", True))  # extra={"console": False}: the file only
    _console.setFormatter(OneLine(FORMAT))
    _console.setLevel(logging.WARNING)
    logging.getLogger().addHandler(_console)
    # Only Flowyard's own logger speaks at INFO: the root stays at WARNING, else every library's
    # chatter would fill the file.
    logging.getLogger("flowyard").setLevel(logging.INFO)
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    _handler = handler
    return path


class _NoQuery(logging.Filter):
    """uvicorn's access line without the address's query: a Jira webhook's token is there (?token=), and the console
    goes to docker logs and the like (review of plans 69-73)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) >= 3 and isinstance(record.args[2], str):
            record.args = (*record.args[:2], record.args[2].split("?", 1)[0], *record.args[3:])
        return True


def attach_server_logs() -> None:
    """Add uvicorn's error log to the file, and keep queries out of its access log on the console. uvicorn sets up its
    loggers when the server starts (removing handlers it did not configure) and keeps them from the root, so this runs
    from the application's start-up, after that."""
    server = logging.getLogger(SERVER_LOGGER)
    if _handler is not None and _handler not in server.handlers:
        server.addHandler(_handler)
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(one, _NoQuery) for one in access.filters):
        access.addFilter(_NoQuery())


def shutdown() -> None:
    """Stop writing the file (tests; a move to another file)."""
    global _handler, _console
    if _handler is None:
        return
    for name in ("", SERVER_LOGGER):
        logging.getLogger(name).removeHandler(_handler)
    if _console is not None:
        logging.getLogger().removeHandler(_console)
        _console = None
    _handler.close()
    _handler = None


def apply_rotation(max_mb: int, backups: int) -> None:
    """Rotate at `max_mb` megabytes and keep `backups` older files, from the next line on."""
    if _handler is None:
        return
    with _handler.lock:  # the rotation itself runs under this lock, in whichever thread writes
        _handler.maxBytes = max_mb * 1024 * 1024
        _handler.backupCount = backups
        _delete_backups_beyond(Path(_handler.baseFilename), backups)


def available_files(settings: Settings) -> list[LogFile]:
    """The logs in the folder (not their backups), Flowyard's own first."""
    folder = log_dir(settings)
    if not folder.is_dir():
        return []
    files = []
    for path in folder.iterdir():
        if _NAME.match(path.name) and path.is_file():
            try:
                files.append(LogFile(path.name, path.stat().st_size))
            except OSError:  # renamed by a rotation meanwhile
                continue
    return sorted(files, key=lambda file: (file.name != OWN_NAME, file.name))


def backups(settings: Settings, name: str) -> list[LogFile]:
    """The files the rotation put aside for the log `name`, the newest first."""
    folder = log_dir(settings)
    if not _NAME.match(name) or not folder.is_dir():
        return []
    found = []
    for path in folder.iterdir():
        match = _BACKUP.match(path.name)
        if match and match[1] == name:
            try:
                info = path.stat()
            except OSError:  # renamed or deleted by a rotation meanwhile
                continue
            found.append((int(match[2]), LogFile(path.name, info.st_size,
                                                 dt.datetime.fromtimestamp(info.st_mtime, dt.UTC))))
    return [file for _number, file in sorted(found, key=lambda item: item[0])]


def safe_path(settings: Settings, name: str, *, with_backups: bool) -> Path | None:
    """The log file called `name` in the folder, or None: only a bare name of a log (or, with
    `with_backups`, of its backup) that exists there - never a path."""
    if not isinstance(name, str) or not (_NAME.match(name) or (with_backups and _BACKUP.match(name))):
        return None
    folder = log_dir(settings)
    path = folder / name
    try:
        if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
            return None
    except OSError:
        return None
    return path


_LEVEL = re.compile(r"^\S+ \S+ (CRITICAL|ERROR|WARNING|INFO|DEBUG)\b")


def _level(line: str) -> str:
    """The level at its place after the time (FORMAT); "" for a line without one (a traceback)."""
    match = _LEVEL.match(line)
    return match[1] if match else ""


TAIL_BYTES = 4 * 1024 * 1024  # never more of the end than this, however long its lines


def _tail(path: Path, limit: int) -> list[str]:
    """The last `limit` lines, read in blocks from the end (a big log is never read whole, nor
    more than TAIL_BYTES of it); a first line torn by the block border is dropped."""
    block = 65536
    blocks: list[bytes] = []
    newlines = read = 0
    with path.open("rb") as file:
        file.seek(0, os.SEEK_END)
        end = file.tell()
        while end > 0 and newlines <= limit and read < TAIL_BYTES:
            step = min(block, end)
            end -= step
            file.seek(end)
            chunk = file.read(step)
            blocks.append(chunk)
            newlines += chunk.count(b"\n")
            read += step
    # at line feeds only: the file's lines, not every character Unicode calls a line's end (review of the audit, 5)
    lines = [line.removesuffix("\r") for line in b"".join(reversed(blocks)).decode("utf-8", errors="replace").split("\n")]
    if lines and lines[-1] == "":
        lines.pop()
    if end > 0 and lines:
        lines = lines[1:]
    return lines[-limit:]


def read_lines(path: Path, *, limit: int, level: str | None, secrets: Sequence[str]) -> list[LogLine]:
    """The last `limit` lines of `path` (then those of `level` among them), secrets hidden."""
    lines, keeping = [], False
    for raw in _tail(path, max(1, limit)):
        line_level = _level(raw)
        if line_level:
            keeping = not level or line_level == level
        if keeping or not level:  # a line without a level (a traceback) goes with the line before it
            lines.append(LogLine(mask(raw, secrets), line_level))
    return lines


def masked_chunks(path: Path, secrets: Sequence[str]) -> Iterator[bytes]:
    """The whole file line by line, secrets hidden (the download)."""
    with path.open("rb") as file:
        for raw in file:
            yield mask(raw.decode("utf-8", errors="replace"), secrets).encode("utf-8")


def _setting_secrets(db: Any, box: Any) -> list[str]:
    """Every stored secret that can be read, one by one (one that cannot leaves the others), read
    in a savepoint so a failed query does not spoil the page's transaction (PostgreSQL)."""
    from .models.oidc import OidcProvider
    from .models.settings import Setting

    from .models.credentials import Credential

    with db.begin_nested():
        stored = list(db.scalars(select(Setting.value).where(Setting.is_secret.is_(True))))
        stored += list(db.scalars(select(OidcProvider.client_secret).where(OidcProvider.client_secret.is_not(None))))
        # the values of credentials too (review of plan 21): a traceback of a run may hold one
        credentials = [value for pair in db.execute(select(Credential.production_values, Credential.uat_values))
                       for value in pair if value is not None]
    values = []
    for value in stored:
        try:
            values.append(box.decrypt(value))
        except Exception:  # noqa: BLE001 - a secret of another key, or damaged: the others are still hidden
            continue
    from .credentials.runtime import SECRET_FIELDS

    for stored_values in credentials:  # each is a JSON object of the values
        try:
            found = json.loads(box.decrypt(stored_values))
        except Exception:  # noqa: BLE001 - one that cannot be read leaves the others
            continue
        values += [value for name, value in found.items() if name in SECRET_FIELDS and isinstance(value, str) and value]
    return values


def known_secrets(db: Any, settings: Settings, box: Any) -> list[str]:
    """The secret values Flowyard knows, to hide wherever they stand: the instance's keys, the
    database password and every stored secret (the directory's bind password, the providers'
    client secrets). Read anew for every view, since a secret may change at any time. A database
    that cannot be read leaves the stored ones out: the log is where people look when it is down."""
    values = [settings.secret_key, settings.encryption_key]
    try:
        values.append(make_url(settings.database_url).password or "")
    except Exception:  # noqa: BLE001 - a URL SQLAlchemy cannot parse has no password to hide here
        pass
    if db is not None and box is not None:
        try:
            values += _setting_secrets(db, box)
        except Exception:  # noqa: BLE001 - see the docstring
            pass
    return sorted({value for value in values if value and len(value) >= 4}, key=len, reverse=True)


# Values Flowyard does not know but that look like secrets: a typo of a password, a token from a
# provider's answer, a key someone pasted. Linear patterns only (possessive where a run could be
# read again): a log line can be long, and the page must not hang on it.
_PATTERNS = [
    # A key and its value: key=value, key: value, "key": "value", 'key': 'value' (JSON, a dict).
    re.compile(r"((?:api[_-]?key|(?:access_|refresh_|id_|auth_)?token|(?:client_)?secret|passw(?:or)?d)"
               r"[\"']?\s*[=:]\s*[\"']?)([^\s\"'&,;}]+)", re.I),
    re.compile(r"(\b(?:Bearer|Basic)\s+)(\S+)", re.I),
    re.compile(r"((?<![A-Za-z0-9_])fy_)([A-Za-z0-9_-]{8,})"),  # an API key; the 6-character preview stays
    # A password in a connection string, scheme://user:password@host: possessive, and the "@" optional,
    # so a run without one is read once and left as it is (Jellyscope: 80 KB used to take seconds).
    re.compile(r"(://[^:/\s]++:)([^@\s]++)(@)?"),
]


def mask(text: str, secrets: Sequence[str]) -> str:
    """`text` with every known secret and whatever looks like one replaced by ***."""
    for value in secrets:
        text = text.replace(value, MASK)
    for pattern in _PATTERNS:
        if pattern.groups >= 3:
            text = pattern.sub(lambda match: match[1] + MASK + match[3] if match[3] else match[0], text)
        else:
            text = pattern.sub(lambda match: match[1] + MASK, text)
    return text
