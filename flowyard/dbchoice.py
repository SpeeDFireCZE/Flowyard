# SPDX-License-Identifier: AGPL-3.0-or-later
# The stored choice adapted from Jellyscope's data/database.json (same author).
"""The database chosen at the first start (spec 2026-11-30-flowyard-database-choice-and-docker-design.md; plan 27).

Flowyard brings no database of its own choosing: with no FLOWYARD_DATABASE_URL, no stored choice and no SQLite
file from before, the admin chooses at the first visit, and the choice is kept in `database.json` in the data
folder (for Flowyard's user only: a PostgreSQL password is in it). SQLite is `flowyard.db` in that folder unless
another file is typed (plan 75: a relative path in the folder, an absolute one anywhere)."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy.engine import URL

from .i18n_keys import N_

FILE = "database.json"
SQLITE_FILE = "flowyard.db"
KINDS = ("sqlite", "postgresql")
FIELDS = ("host", "port", "database", "user", "password")
NAME = re.compile(r"[A-Za-z0-9._-]{1,253}")
# A database chosen on the page that does not answer later (run.py, the outage page): its choice, not the variable.
FILL_IN = N_("Fill in the host, the database and the user.")
BAD_HOST = N_("The host is a name or an IP address.")
BAD_PORT = N_("The port is a number from 1 to 65535.")
MIXED = N_("Choose PostgreSQL, or leave its password empty.")
# SQLite's file (plan 75; the owner, 9. 12. 2026): relative in the data folder, absolute anywhere; a database's name
SQLITE_ENDINGS = (".db", ".sqlite", ".sqlite3")
SQLITE_NAME = N_("SQLite's file ends in .db, .sqlite or .sqlite3.")
SQLITE_FOLDER = N_("The folder of SQLite's file must exist and Flowyard must be allowed to write into it.")
# review of plans 74-75: "..", "?", "#" and "%" would reach SQLite's URL or leave the data folder (M1, I3); a file of
# another application, or no database at all, is never Flowyard's (M2)
SQLITE_PLAIN = N_("SQLite's file is a plain path, without “..”, “?”, “#” or “%”.")
SQLITE_FOREIGN = N_("This file holds something else than Flowyard's database: choose another file.")
# security review of 1.1.2: before anyone signs in, a file name in the data folder only (I1); a whole path, the signed-in
# admin's, never in a folder inside the data folder, where Flowyard deletes (M3), and only Flowyard's own (I1)
SQLITE_HERE = N_("Here only a file name in the data folder (flowyard.db): a whole path can be chosen in Settings → "
                 "Database once you are signed in.")
SQLITE_WHERE = N_("A file name in the data folder, or a whole path; never in a folder inside the data folder.")
SQLITE_OWN = N_("SQLite's file and its folder must be Flowyard's own: no link, no file of another user or that others "
                "may read, no folder others may write into.")
CHECK_THE_CHOICE = N_("Check that the database server runs, that its user and database exist and that the choice "
                      "in {file} is right.")


def host_of(text: Any) -> str | None:
    """A host as libpq takes it: an IP address (IPv6 with or without brackets) or a name; None for anything else,
    so nothing of a URL comes in through it (review of plan 27, I3)."""
    if not isinstance(text, str):
        return None
    found = text.strip()
    if found.startswith("[") and found.endswith("]"):
        found = found[1:-1]
    try:
        return str(ipaddress.ip_address(found))
    except ValueError:
        return found if NAME.fullmatch(found) else None


def port_of(value: Any) -> int | None:
    """A port from 1 to 65535, as a number or its ASCII digits; None for anything else (true is no port)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 5:
        value = int(value)
    return value if isinstance(value, int) and 1 <= value <= 65535 else None


def typed_of(form: Any) -> dict[str, str]:
    """What the form sent, the password apart (never written back)."""
    found = {name: str(form.get(name) or "").strip() for name in ("host", "port", "database", "user", "path")}
    found["kind"] = "postgresql" if form.get("kind") == "postgresql" else "sqlite"
    return found


def choice_of(typed: dict[str, str], password: str, data_dir: Path | None = None, *,
              anywhere: bool = False) -> tuple[dict[str, Any] | None, str | None]:
    """(the choice, None) or (None, why not); `data_dir`: where a relative SQLite file is (its folder checked);
    `anywhere`: a whole path may be chosen (the signed-in admin's Settings → Database, never the first start's page)."""
    if typed["kind"] == "sqlite":
        # a password typed for PostgreSQL never saves SQLite silently (review I6); a host left from a PostgreSQL
        # that did not answer does not stop a switch to SQLite (the password never comes back, the host does)
        return (None, MIXED) if password else _sqlite_choice(typed.get("path", ""), data_dir, anywhere)
    if not (typed["host"] and typed["database"] and typed["user"]):
        return None, FILL_IN
    host, port = host_of(typed["host"]), port_of(typed["port"] or "5432")
    if host is None:
        return None, BAD_HOST
    if port is None:
        return None, BAD_PORT
    return {"kind": "postgresql", "host": host, "port": port, "database": typed["database"], "user": typed["user"],
            "password": password}, None


def described_url(url: str) -> str:
    """The database of a URL in a few words, never its password (the first account's page; the owner, 30. 11.)."""
    from sqlalchemy import make_url

    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite":
        return f"SQLite in {parsed.database}"
    return f"PostgreSQL {parsed.database} at {parsed.host}:{parsed.port or 5432}"


def _sqlite_choice(text: str, data_dir: Path | None, anywhere: bool = False) -> tuple[dict[str, Any] | None,
                                                                                    str | None]:
    """SQLite's file as typed (plan 75): none or the default kept as before ({"kind": "sqlite"})."""
    text = text.strip()
    if not text or text == SQLITE_FILE:
        return {"kind": "sqlite"}, None
    given = Path(text)
    if ".." in given.parts or any(mark in text for mark in "?#%") or not text.isprintable():
        return None, SQLITE_PLAIN
    name = given.name.lower()
    if not name.endswith(SQLITE_ENDINGS) or name in SQLITE_ENDINGS:
        return None, SQLITE_NAME
    bare = not given.is_absolute() and given.parent == Path(".")  # in the data folder, made at the save if new
    if not bare and not (anywhere and given.is_absolute()):
        return None, SQLITE_WHERE if anywhere else SQLITE_HERE
    if data_dir is not None:
        where = given if given.is_absolute() else data_dir / given
        if not bare:
            if _inside(where.parent, data_dir) and where.parent.resolve() != data_dir.resolve():
                return None, SQLITE_WHERE
            if not where.parent.is_dir() or not os.access(where.parent, os.W_OK):
                return None, SQLITE_FOLDER
            if not _own_folder(where.parent):
                return None, SQLITE_OWN
        if not _own_file(where):
            return None, SQLITE_OWN
        if _foreign(where):
            return None, SQLITE_FOREIGN
    return {"kind": "sqlite", "path": text}, None


def _inside(folder: Path, data_dir: Path) -> bool:
    try:
        folder.resolve().relative_to(data_dir.resolve())
    except ValueError:
        return False
    return True


def _own_folder(folder: Path) -> bool:
    """Flowyard's or root's, and nobody else may write into it unless it is sticky as /tmp (security review, I1)."""
    found = folder.stat()
    return found.st_uid in (os.geteuid(), 0) and (not found.st_mode & 0o022 or bool(found.st_mode & stat.S_ISVTX))


def _own_file(path: Path) -> bool:
    """None there yet, or a plain file of Flowyard's that nobody else may read or write (no link: security review,
    I1)."""
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        return True
    return stat.S_ISREG(found.st_mode) and found.st_uid == os.geteuid() and not found.st_mode & 0o077


def _foreign(path: Path) -> bool:
    """Whether a file there holds something else than Flowyard's database: no SQLite file, or tables of another
    application (review of plans 74-75, M2); an empty file holds nothing yet."""
    if not path.is_file() or path.stat().st_size == 0:
        return False
    import sqlite3
    from contextlib import closing

    from .models import Base

    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
            names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.Error:
        return True
    return bool(names - set(Base.metadata.tables) - {"alembic_version", "sqlite_sequence"})


def sqlite_path(choice: dict[str, Any], data_dir: Path) -> Path:
    """SQLite's file of a choice: its path (relative: in the data folder), or flowyard.db in the data folder."""
    given = Path(choice.get("path") or SQLITE_FILE)
    return given if given.is_absolute() else data_dir / given


def described(choice: dict[str, Any], data_dir: Path) -> str:
    """The choice in a few words, for the page that says what was chosen."""
    if choice["kind"] == "sqlite":
        return f"SQLite in {sqlite_path(choice, data_dir)}"
    return f"PostgreSQL {choice['database']} at {choice['host']}:{choice['port']}"


class Damaged(ValueError):
    """The stored choice cannot be read (config.load_settings says so: a choice made is never asked again)."""


def load(data_dir: Path) -> dict[str, Any] | None:
    """The stored choice, or None when there is none."""
    path = data_dir / FILE
    try:
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise Damaged(str(error)) from None
    except UnicodeDecodeError:
        raise Damaged("not UTF-8 text") from None
    try:
        found = json.loads(text)
    except ValueError as error:
        raise Damaged(f"not JSON ({error})") from None
    if not isinstance(found, dict) or found.get("kind") not in KINDS:
        raise Damaged('its "kind" is neither "sqlite" nor "postgresql"')
    if found["kind"] == "postgresql" and (
            host_of(found.get("host")) is None or port_of(found.get("port")) is None
            or not all(isinstance(found.get(name), str) and found.get(name) for name in ("database", "user"))
            or not isinstance(found.get("password"), str)):
        raise Damaged("a PostgreSQL choice needs a host (a name or an IP address), a port from 1 to 65535, and a "
                      "database, a user and a password as text")
    if found["kind"] == "sqlite" and "path" in found and (
            not isinstance(found["path"], str) or not found["path"].strip()
            or _sqlite_choice(found["path"], None, anywhere=True)[0] is None):
        raise Damaged('a SQLite choice\'s "path" is a file whose name ends in .db, .sqlite or .sqlite3')
    return found


def save(data_dir: Path, choice: dict[str, Any]) -> None:
    """Keep the choice: written whole (a temporary file in the folder, then renamed over), for Flowyard only."""
    data_dir.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".database-", suffix=".json", dir=data_dir)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as written:
            json.dump(choice, written, indent=2)
            written.flush()
            os.fsync(written.fileno())  # whole on the disk before it takes the old one's place (review M15)
        os.chmod(temporary, 0o600)
        os.replace(temporary, data_dir / FILE)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def url_of(choice: dict[str, Any], data_dir: Path) -> str:
    """The database URL of a choice: SQLite's file (sqlite_path), or PostgreSQL with every value escaped."""
    if choice["kind"] == "sqlite":
        return f"sqlite:///{sqlite_path(choice, data_dir)}"
    host, port = host_of(choice["host"]), port_of(choice["port"])
    if host is None or port is None:
        raise ValueError("a PostgreSQL choice needs a host and a port")
    return URL.create("postgresql+psycopg", username=str(choice["user"]), password=str(choice["password"]),
                      host=host, port=port, database=str(choice["database"])).render_as_string(hide_password=False)


def check(url: str) -> Any:
    """Whether Flowyard can use the database at `url`: it connects and makes and drops a table there. None when
    it can, else the db.DatabaseUnavailable that says what to do. A test of SQLite leaves no file behind (one would
    count as chosen; config.load_settings)."""
    import secrets

    from sqlalchemy import make_url, text
    from sqlalchemy.exc import SQLAlchemyError

    from .db import describe_database_error, make_engine, sqlite_filename

    parsed = make_url(url)
    made: list[Path] = []
    if parsed.get_backend_name() == "sqlite":
        path = Path(sqlite_filename(parsed) or "").resolve()  # cleaned up where it is (security review, I1)
        if not path.exists():
            made = [path, *(path.with_name(path.name + end) for end in ("-wal", "-shm", "-journal"))]
    engine = make_engine(url)
    try:
        table = f"flowyard_check_{secrets.token_hex(4)}"
        with engine.begin() as connection:
            connection.execute(text(f"CREATE TABLE {table} (id integer)"))
            connection.execute(text(f"DROP TABLE {table}"))
        return None
    except SQLAlchemyError as error:
        return describe_database_error(url, error)
    finally:
        engine.dispose()
        for one in made:
            one.unlink(missing_ok=True)


def choice_app(settings: Any, on_chosen: Any) -> Any:
    """The page that asks for the database (dbchoice_page.py: it imports the web part, which the settings do not need)."""
    from .dbchoice_page import choice_app as made

    return made(settings, on_chosen)
