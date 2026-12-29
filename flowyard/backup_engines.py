# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a backup is written and read back, by database (plan 30, Task 5; spec 2026-12-03 evening, §5): SQLite through
its own backup API (a consistent copy of a live database, written back the same way: never a file copied over the
live one), PostgreSQL through pg_dump, and back as one transaction: pg_restore turns the backup into SQL and psql runs
the dropping of the tables and that SQL together, so a restore that fails leaves the database as it was (review of
plan 30, C1). The tools are of at least the server's version; the password is in their environment only, never on
their command line."""
from __future__ import annotations

import glob
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url

from .i18n_keys import N_

NO_TOOL = N_("{tool} is not installed here. Install postgresql-client-{major}: the database runs on PostgreSQL {major}.")
OLD_TOOL = N_("{tool} here is of PostgreSQL {found}, and the database runs on {major}: an older one cannot back it up. "
              "Install postgresql-client-{major}.")
TOOL_FAILED = N_("{tool} failed: {output}")
DAMAGED = N_("The backup is damaged: {output}")
UNREADABLE = N_("The database cannot be read: {output}")
TOOL_SECONDS = 6 * 3600


class BackupFailed(Exception):
    """A backup or a restore did not succeed: an English text key and its values (shown translated)."""

    def __init__(self, key: str, values: dict[str, Any] | None = None) -> None:
        self.key, self.values = key, values or {}
        super().__init__(key.format(**self.values))


def sqlite_path(database_url: str) -> Path:
    return Path(make_url(database_url).database or "")


def sqlite_dump(database_url: str, into: Path) -> None:
    """A copy of the live database; a file of its own (no WAL), so it reads in a read-only folder (review M2)."""
    try:
        live = sqlite3.connect(sqlite_path(database_url), timeout=30)
        copy = sqlite3.connect(into)
        try:
            live.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")
        finally:
            copy.close()
            live.close()
    except sqlite3.DatabaseError as error:
        raise BackupFailed(UNREADABLE, {"output": str(error)[:300]}) from None


def sqlite_copy_back(source: sqlite3.Connection, live: Path) -> None:
    """The backup into the live database through SQLite (its WAL and locks respected), as one write."""
    target = sqlite3.connect(live, timeout=30)
    try:
        source.backup(target)
    finally:
        target.close()


def _set_aside(live: Path) -> None:
    """A live database SQLite cannot read, kept beside under another name (manage.py restore without a backup
    first, review M3): the restore writes a new one."""
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    for suffix in ("", "-wal", "-shm"):
        part = live.with_name(live.name + suffix)
        if part.exists():
            part.rename(live.with_name(f"{live.name}.damaged-{stamp}{suffix}"))


def _readable(live: Path) -> bool:
    try:
        connection = sqlite3.connect(f"{live.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            connection.close()
    except sqlite3.DatabaseError:
        return False


def sqlite_restore(database_url: str, backup: Path, *, set_aside_damaged: bool = False) -> None:
    """The backup, checked first, written into the live database."""
    live = sqlite_path(database_url)
    try:
        source = sqlite3.connect(f"{backup.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.DatabaseError as error:
        raise BackupFailed(DAMAGED, {"output": str(error)[:300]}) from None
    try:
        said = source.execute("PRAGMA quick_check").fetchone()[0]
        if said != "ok":
            raise BackupFailed(DAMAGED, {"output": said[:300]})
        if set_aside_damaged and live.exists() and not _readable(live):
            _set_aside(live)
        sqlite_copy_back(source, live)
    except sqlite3.DatabaseError as error:
        raise BackupFailed(DAMAGED, {"output": str(error)[:300]}) from None
    finally:
        source.close()


def _libpq(database_url: str) -> tuple[str, dict[str, str]]:
    """The address for libpq without the password, and the environment that carries it."""
    url = make_url(database_url)
    environment = dict(os.environ, PGCONNECT_TIMEOUT=os.environ.get("PGCONNECT_TIMEOUT", "15"))
    if url.password:
        environment["PGPASSWORD"] = str(url.password)
    return url.set(drivername="postgresql", password=None).render_as_string(hide_password=False), environment


def _major(tool: str) -> int | None:
    try:
        said = subprocess.run([tool, "--version"], capture_output=True, text=True, timeout=30, check=False).stdout
    except OSError:
        return None
    found = re.search(r"\)\s+(\d+)", said)
    return int(found.group(1)) if found else None


def pg_tool(name: str, server_major: int) -> str:
    """The oldest installed `name` (pg_dump, pg_restore) of at least the server's major version."""
    candidates = {path for path in (shutil.which(name), *glob.glob(f"/usr/lib/postgresql/*/bin/{name}")) if path}
    installed = sorted((major, path) for path in candidates if (major := _major(path)) is not None)
    usable = [path for major, path in installed if major >= server_major]
    if usable:
        return usable[0]
    if installed:  # as Ubuntu 24.04 gives 16 and its owner has a database of 17
        raise BackupFailed(OLD_TOOL, {"tool": name, "major": server_major, "found": installed[-1][0]})
    raise BackupFailed(NO_TOOL, {"tool": name, "major": server_major})


def _server_major(engine: Any) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text("SELECT current_setting('server_version_num')::int / 10000")).scalar_one())


def _run(tool: str, arguments: list[str], environment: dict[str, str]) -> None:
    name = Path(tool).name
    try:
        done = subprocess.run([tool, *arguments], capture_output=True, text=True, env=environment,
                              timeout=TOOL_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BackupFailed(TOOL_FAILED, {"tool": name, "output": str(error)[:500]}) from None
    if done.returncode != 0:
        raise BackupFailed(TOOL_FAILED, {"tool": name, "output": (done.stderr or done.stdout).strip()[-500:]})


def pg_dump(engine: Any, database_url: str, into: Path) -> None:
    address, environment = _libpq(database_url)
    tool = pg_tool("pg_dump", _server_major(engine))
    _run(tool, ["--format=custom", "--no-owner", "--no-privileges", f"--file={into}", f"--dbname={address}"],
         environment)


def restore_script(tool: str, backup: Path, into: Path, environment: dict[str, str]) -> Path:
    """The backup as SQL (pg_restore without a database), into a private file."""
    _run(tool, ["--no-owner", "--no-privileges", f"--file={into}", str(backup)], environment)
    return into


def pg_restore(engine: Any, database_url: str, backup: Path) -> None:
    """The tables of the schema dropped and the backup's SQL run in one transaction (psql --single-transaction,
    ON_ERROR_STOP): a failure rolls the dropping back too."""
    address, environment = _libpq(database_url)
    major = _server_major(engine)
    restorer, psql = pg_tool("pg_restore", major), pg_tool("psql", major)
    _run(restorer, ["--list", str(backup)], environment)  # a file pg_restore can read, before anything else
    with engine.connect() as connection:
        tables = inspect(connection).get_table_names()
    engine.dispose()
    with tempfile.TemporaryDirectory(prefix="flowyard-restore-") as work:
        drops = Path(work) / "drops.sql"
        drops.write_text("".join(f'DROP TABLE IF EXISTS "{table.replace(chr(34), chr(34) * 2)}" CASCADE;\n'
                                 for table in tables))
        script = restore_script(restorer, backup, Path(work) / "restore.sql", environment)
        _run(psql, ["-X", "-q", "-v", "ON_ERROR_STOP=1", "--single-transaction", f"--file={drops}",
                    f"--file={script}", f"--dbname={address}"], environment)
