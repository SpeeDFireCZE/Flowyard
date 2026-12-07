# SPDX-License-Identifier: AGPL-3.0-or-later
# The stored choice adapted from Jellyscope's data/database.json (same author).
"""The database chosen at the first start (spec 2026-11-30-flowyard-database-choice-and-docker-design.md; plan 27).

Flowyard brings no database of its own choosing: with no FLOWYARD_DATABASE_URL, no stored choice and no SQLite
file from before, the admin chooses at the first visit, and the choice is kept in `database.json` in the data
folder (for Flowyard's user only: a PostgreSQL password is in it). SQLite is always `flowyard.db` in that
folder: no form names a file anywhere else."""
from __future__ import annotations

import ipaddress
import json
import os
import re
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
    found = {name: str(form.get(name) or "").strip() for name in ("host", "port", "database", "user")}
    found["kind"] = "postgresql" if form.get("kind") == "postgresql" else "sqlite"
    return found


def choice_of(typed: dict[str, str], password: str) -> tuple[dict[str, Any] | None, str | None]:
    """(the choice, None) or (None, why not)."""
    if typed["kind"] == "sqlite":
        # a password typed for PostgreSQL never saves SQLite silently (review I6); a host left from a PostgreSQL
        # that did not answer does not stop a switch to SQLite (the password never comes back, the host does)
        return (None, MIXED) if password else ({"kind": "sqlite"}, None)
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


def described(choice: dict[str, Any], data_dir: Path) -> str:
    """The choice in a few words, for the page that says what was chosen."""
    if choice["kind"] == "sqlite":
        return f"SQLite in {data_dir / SQLITE_FILE}"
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
    """The database URL of a choice: SQLite's file in the data folder, or PostgreSQL with every value escaped."""
    if choice["kind"] == "sqlite":
        return f"sqlite:///{data_dir / SQLITE_FILE}"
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
        path = Path(sqlite_filename(parsed) or "")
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
