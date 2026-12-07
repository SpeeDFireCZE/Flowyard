# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bring a database to the newest schema with Alembic.

The server calls upgrade_to_head() on start (unless FLOWYARD_AUTO_MIGRATE=0) and the
`python manage.py migrate` command calls it on demand - from separate processes, which may run
at the same time. They migrate one after the other instead of colliding: on PostgreSQL an
advisory lock orders them, on SQLite an exclusive lock on a file next to the database.

The steps of one run go in one transaction (migrations/env.py: one begin_transaction, no
transaction_per_migration), so a run that fails or is cut off leaves nothing of itself behind: the
database stays at the revision the run started from, and the next start begins there again.
PostgreSQL rolls DDL back by itself; for SQLite see _prepare_sqlite(), which also explains why
SQLite migrations run with foreign keys off and check them after every step."""
from __future__ import annotations

import functools
import logging
import os
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import event, text
from sqlalchemy.engine import Engine, make_url

from .db import make_engine, normalize_database_url, sqlite_filename

try:
    import fcntl
except ImportError:
    # Windows is not a target platform. Migrations run there without the file lock, so two
    # processes starting at the same moment on a new SQLite file can still collide.
    fcntl = None

log = logging.getLogger("flowyard.dbmigrate")

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
# Any fixed 64-bit number; identifies Flowyard's migration lock among advisory locks.
PG_MIGRATION_LOCK = 704_118_210_041
SQLITE_LOCK_SUFFIX = ".migration-lock"


class DatabaseTooNew(RuntimeError):
    """The database was migrated by a newer Flowyard than this one."""


class DatabaseTooOld(RuntimeError):
    """The database is behind this Flowyard and automatic migration is off."""


class ForeignKeyViolation(RuntimeError):
    """A migration step left rows whose foreign key points at no row (SQLite)."""


def _config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


@functools.cache
def head_revision() -> str:
    """The newest revision, read from the migration files once a process (they do not change while it runs)."""
    return ScriptDirectory.from_config(_config()).get_current_head()


def _revision_of(connection) -> str | None:
    return MigrationContext.configure(connection).get_current_revision()


def current_revision(database_url: str) -> str | None:
    engine = make_engine(database_url)
    try:
        with engine.connect() as conn:
            return _revision_of(conn)
    finally:
        engine.dispose()


def is_known_revision(revision: str | None) -> bool:
    """Whether this Flowyard's migrations know the revision (one of a newer Flowyard: no)."""
    if not revision:
        return False
    try:
        return ScriptDirectory.from_config(_config()).get_revision(revision) is not None
    except Exception:  # noqa: BLE001 - Alembic raises several error types for unknown ids
        return False


def _refuse_unknown_revision(revision: str | None) -> None:
    if revision is None:
        return
    if not is_known_revision(revision):
        raise DatabaseTooNew(f"Database revision {revision} is newer than this Flowyard; upgrade Flowyard.")


def connection_error(database_url: str) -> Exception | None:
    """Why the database does not answer now - the exception of one connection (on PostgreSQL
    with make_engine's connect timeout) and SELECT 1, for db.describe_database_error -, or
    None once it does."""
    try:
        engine = make_engine(database_url)
    except Exception as error:  # noqa: BLE001 - a URL that cannot be used cannot be connected to either
        return error
    try:
        with engine.connect() as conn:
            if engine.dialect.name == "sqlite":
                # SELECT 1 does not see a write lock in WAL mode; the start would then wait for it and
                # fail after the busy timeout, so the page went away and came back every 15 s.
                conn.exec_driver_sql("BEGIN IMMEDIATE")
                conn.exec_driver_sql("ROLLBACK")
            else:
                conn.execute(text("SELECT 1"))
    except Exception as error:  # noqa: BLE001 - any failure means "not yet"; the caller says why
        return error
    finally:
        engine.dispose()
    return None


def check_revision(database_url: str) -> None:
    """For servers that do not migrate by themselves (FLOWYARD_AUTO_MIGRATE=0): refuse a
    database that is not exactly at this Flowyard's revision."""
    current, head = current_revision(database_url), head_revision()
    if current == head:
        return
    _refuse_unknown_revision(current)
    raise DatabaseTooOld(f"The database is at revision {current or 'none (empty)'}, this Flowyard needs {head}. "
                         "Run: python manage.py migrate")


def migration_lock_path(database_url: str) -> Path | None:
    """The file whose lock orders migrations of a SQLite database file (None: PostgreSQL, or a
    database without a file, which no other process can see)."""
    url = make_url(normalize_database_url(database_url))
    if url.get_backend_name() != "sqlite":
        return None
    filename = sqlite_filename(url)
    return None if filename is None else Path(filename + SQLITE_LOCK_SUFFIX)


@contextmanager
def _sqlite_migration_lock(database_url: str) -> Iterator[None]:
    """Hold an exclusive lock on <database file>.migration-lock while migrating; a second
    process waits here until the first one is done. The file stays (removing a lock file
    races with the next process that opens it). Never the database file itself: closing any
    descriptor of it would drop SQLite's own POSIX locks held in this process."""
    path = migration_lock_path(database_url)
    descriptor = None
    if path is not None and fcntl is not None:
        try:
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            pass  # e.g. the directory does not exist: SQLite then reports the real problem itself
    if descriptor is None:
        yield
        return
    try:
        _lock(descriptor, path)
        yield
    finally:
        os.close(descriptor)  # releases the lock


def _lock(descriptor: int, path: Path) -> None:
    """Take the lock; say so when it means waiting, since the holder may be a stuck or
    suspended `manage.py migrate`. A filesystem that cannot lock (some network and FUSE
    filesystems: ENOLCK, EOPNOTSUPP) gets a warning and a migration without the lock."""
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:  # another process holds it
            log.warning("Waiting for another migration to finish (lock %s)", path)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
    except OSError as error:
        log.warning("Cannot lock %s (%s); migrating without the lock, so do not start another Flowyard "
                    "or manage.py on this database meanwhile", path, error.strerror or error)


def migration_engine(database_url: str) -> Engine:
    """The engine migrations run on (also for developers' alembic command, see migrations/env.py)."""
    engine = make_engine(database_url)
    if engine.dialect.name == "sqlite":
        _prepare_sqlite(engine)
    return engine


def _prepare_sqlite(engine: Engine) -> None:
    """Make DDL on this engine's connections transactional and switch foreign keys off - for
    the migration engine only.

    In its default (legacy) mode Python's sqlite3 driver starts a transaction only before
    INSERT/UPDATE/DELETE, so CREATE TABLE and friends commit one by one, and a crash in the
    middle of a migration leaves tables without their alembic_version row. SQLAlchemy's
    documented recipe ("Enabling Non-Legacy SQLite Transactional Modes", SQLAlchemy 2.x SQLite
    dialect docs) takes the transaction handling over from the driver: the driver emits no
    BEGIN, SQLAlchemy emits it at the start of every transaction (the driver still commits
    and rolls back). IMMEDIATE takes the write lock at once, so a migration never has to
    upgrade a read lock while the server writes. The application's own engine keeps the
    driver's default: there plain SELECTs stay outside transactions (see db.lock_row).

    Foreign keys: SQLite ignores PRAGMA foreign_keys inside a transaction, so it is set here,
    on connect (after db.make_engine's PRAGMA foreign_keys=ON). With them on, the DROP TABLE of
    a batch rebuild of a parent table (render_as_batch; e.g. users) would delete the child rows
    through ON DELETE CASCADE (user_sessions). Off, nothing cascades; check_foreign_keys() runs
    after every step instead, before the commit - SQLite's documented procedure for schema
    changes ALTER TABLE cannot do (https://www.sqlite.org/lang_altertable.html#otheralter)."""
    @event.listens_for(engine, "connect")
    def _no_driver_begin(dbapi_connection, _record) -> None:
        dbapi_connection.isolation_level = None
        dbapi_connection.execute("PRAGMA foreign_keys=OFF")

    @event.listens_for(engine, "begin")
    def _begin_immediate(connection) -> None:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def check_foreign_keys(connection, revision: str | None) -> None:
    """Fail a migration step that left rows whose foreign key points at no row; raised before
    the commit, the exception rolls the whole run back (one transaction). Called after every step by
    migrations/env.py. SQLite only: PostgreSQL enforces foreign keys itself, always."""
    if connection.dialect.name != "sqlite":
        return
    rows = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
    if not rows:
        return
    broken = Counter(f"{table} -> {parent}" for table, _rowid, parent, _key in rows)
    summary = ", ".join(f"{pair}: {count} row(s)" for pair, count in sorted(broken.items()))
    raise ForeignKeyViolation(f"Migration {revision} leaves rows whose foreign key points at no row ({summary}); "
                              "it was rolled back.")


def upgrade_to_head(database_url: str) -> tuple[str | None, str]:
    """Migrate to the newest schema. Returns the revisions before (None: an empty database)
    and after."""
    with _sqlite_migration_lock(database_url):
        return _upgrade(database_url)


def _upgrade(database_url: str) -> tuple[str | None, str]:
    engine = migration_engine(database_url)
    try:
        with engine.connect() as conn:
            postgres = conn.dialect.name == "postgresql"
            if postgres:
                conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": PG_MIGRATION_LOCK})
                conn.commit()
            try:
                before = _revision_of(conn)
                _refuse_unknown_revision(before)
                conn.commit()
                if before == head_revision():  # nothing to do: the migration files are not read again
                    return before, before
                config = _config()
                config.attributes["connection"] = conn
                command.upgrade(config, "head")
                after = _revision_of(conn)
                conn.commit()
                return before, after
            finally:
                if postgres:
                    conn.rollback()
                    conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": PG_MIGRATION_LOCK})
                    conn.commit()
    finally:
        engine.dispose()
