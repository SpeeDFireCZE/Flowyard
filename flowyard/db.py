# SPDX-License-Identifier: AGPL-3.0-or-later
"""Database engine and session handling (SQLAlchemy 2, SQLite or PostgreSQL), and why a
database cannot be used (describe_database_error)."""
from __future__ import annotations

import getpass
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, TypeVar
from urllib.parse import parse_qsl, unquote

from sqlalchemy import create_engine, delete, event, func, inspect, select, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import ArgumentError, DBAPIError, IntegrityError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool
from sqlalchemy.util import asbool

from .config import redact_url
from .i18n_keys import N_
from .models import utcnow

SQLITE_BUSY_TIMEOUT_MS = 5000
QUICK_WAIT_MS = 200  # for a write that may be skipped (Database.quick_session)
# A PostgreSQL server that does not answer fails the connection after this many seconds, not
# after the operating system's TCP timeout (minutes). A connect_timeout in the URL wins.
PG_CONNECT_TIMEOUT_SECONDS = 10
PG_DEFAULT_PORT = 5432
INSIST_SECONDS = 45.0  # what a run writes is tried again so long; less than a lease (runs/queue.LEASE)
SAY_EVERY = 60.0  # seconds between two lines of the log on a database that stays away
Given = TypeVar("Given")
log = logging.getLogger("flowyard.database")


def normalize_database_url(url: str) -> str:
    """Use the psycopg 3 driver for plain postgresql:// URLs."""
    parsed = make_url(url)
    if parsed.drivername in ("postgresql", "postgres"):
        parsed = parsed.set(drivername="postgresql+psycopg")
    return parsed.render_as_string(hide_password=False)


def _configure_sqlite(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
        cursor.close()


def database_error_text(error: BaseException) -> str:
    """One line saying why the database failed (the driver's message; it never holds the password)."""
    cause = getattr(error, "orig", None) or error
    lines = [line.strip() for line in str(cause).splitlines() if line.strip()]
    return lines[0] if lines else error.__class__.__name__


# PostgreSQL's pool (plan 56; as the owner's Jellyscope: jellyscope/db.py, "Connection pool"; its size and switch in
# Settings → Database, flowyard/db_pool.py): a wait for a free
# connection of 10 s, then a clear answer (web.base.unhandled_response: 503); a connection older than 5 minutes
# replaced when it is next taken (a firewall or NAT drops an idle one; SQLAlchemy closes no idle connection by itself,
# so at most the pool's size stays open); the most recently used lent first, so the spare ones stay spare.
POOL_TIMEOUT_SECONDS = 10
POOL_RECYCLE_SECONDS = 300
DEFAULT_POOL_SIZE = 12
# TCP keepalives (better than Jellyscope, plan 56): a connection that died on the way is found in about a minute
# (30 s quiet, then 3 tries 10 s apart), not after the system's timeout (Linux: two hours) under a long query
KEEPALIVES = {"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3}


def make_engine(url: str, *, pool_size: int = DEFAULT_POOL_SIZE, pooled: bool = True) -> Engine:
    """An engine for `url`. PostgreSQL: a pool of at most `pool_size` connections, or none (`pooled` False: a connection
    for each use, PgBouncer in front); what the URL sets of the connection wins. An error never says a statement's values
    (hide_parameters): they are people's data, and the log would keep them."""
    url = normalize_database_url(url)
    backend = make_url(url).get_backend_name()
    if backend == "sqlite":
        # a file lends a connection to every run at once and the pages (up to 256 runs: review of plans 74-75, M6);
        # SQLite's own lock orders the writes. A database in memory keeps SQLAlchemy's pool of its own.
        lend = {"pool_size": DEFAULT_POOL_SIZE, "max_overflow": -1} if sqlite_filename(make_url(url)) else {}
        engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": SQLITE_BUSY_TIMEOUT_MS / 1000},
                               hide_parameters=True, **lend)
        _configure_sqlite(engine)
        return engine
    if backend == "postgresql":
        given = make_url(url).query
        connection = {key: value for key, value in {"connect_timeout": PG_CONNECT_TIMEOUT_SECONDS, **KEEPALIVES}.items()
                      if key not in given}
        if not pooled:
            return create_engine(url, poolclass=NullPool, connect_args=connection, hide_parameters=True)
        return create_engine(url, hide_parameters=True, pool_pre_ping=True, pool_size=pool_size,
                             max_overflow=0, pool_timeout=POOL_TIMEOUT_SECONDS, pool_recycle=POOL_RECYCLE_SECONDS,
                             pool_use_lifo=True, connect_args=connection)
    raise ValueError(f"Unsupported database backend: {backend}")


# What pysqlite's connect() takes from a sqlite:// URL's query; with uri=true SQLAlchemy hands
# the rest of the query on to SQLite as the URI's query.
_PYSQLITE_ARGUMENTS = ("uri", "timeout", "isolation_level", "detect_types", "check_same_thread", "cached_statements")
_URI_PARTS = re.compile(r"(?P<path>[^?#]*)(?:\?(?P<query>[^#]*))?")


def sqlite_filename(url: URL) -> str | None:
    """The file SQLite opens for a sqlite:// URL; None for a database in memory or a private
    temporary one. Follows how SQLAlchemy's pysqlite dialect passes the URL on
    (create_connect_args) and SQLite's rules for URI filenames (https://www.sqlite.org/uri.html)."""
    name, uri = url.database or "", asbool(url.query.get("uri", False))
    if uri:
        query = {key: value for key, value in url.query.items() if key not in _PYSQLITE_ARGUMENTS}
        if query:
            name += "?" + "&".join(f"{key}={query[key]}" for key in sorted(query))
    if name in ("", ":memory:"):
        return None
    if not (uri and name.startswith("file:")):
        return name  # a plain file name (SQLite takes only a lowercase "file:" for a URI)
    rest = name[len("file:"):]
    if rest.startswith("//"):
        authority, slash, rest = rest[2:].partition("/")
        if authority not in ("", "localhost"):
            return None  # SQLite refuses to open it and says why
        rest = slash + rest
    parts = _URI_PARTS.match(rest)
    path, options = unquote(parts["path"]), dict(parse_qsl(parts["query"] or "", keep_blank_values=True))
    if path in ("", ":memory:") or options.get("mode") == "memory" or options.get("vfs") == "memdb":
        return None
    return path


def _texts(values: Mapping[str, Any] | None) -> dict[str, str]:
    return {name: str(value) for name, value in (values or {}).items()}


# Adapted from Jellyscope (same author): its DatabaseUnavailable and _why_unopenable, written
# anew for SQLAlchemy and PostgreSQL.
class DatabaseUnavailable(Exception):
    """The database cannot be used, said so that a person knows what to do.

    A sentence and an advice, each a translation key (marked with N_()) and its values, kept
    apart so a page can show them in the reader's language: the interface language stored in
    the database cannot be read now. str(error) is English (the console and the log),
    text(language) any language. retryable: the database may come up by itself (PostgreSQL
    does not accept the connection yet, SQLite is locked), so trying again later makes sense;
    otherwise somebody has to change something first. The values never hold the password of the database URL.

    page_key and page_values: the sentence for a page open to anyone who reaches the server
    (outage.py), when it must say less than the console - without PostgreSQL's host, port,
    user or database (None: the same sentence)."""

    def __init__(self, key: str, values: Mapping[str, Any] | None = None, *, advice_key: str | None = None,
                 advice_values: Mapping[str, Any] | None = None, retryable: bool = False,
                 page_key: str | None = None, page_values: Mapping[str, Any] | None = None) -> None:
        self.key = key
        self.values = _texts(values)
        self.advice_key = advice_key
        self.advice_values = _texts(advice_values)
        self.retryable = retryable
        self.page_key = page_key or key
        self.page_values = _texts(page_values) if page_key else self.values
        super().__init__(key)

    def text(self, language: str) -> str:
        from .i18n import translate_with  # only when shown: raising the error needs no translations

        sentence = translate_with(self.key, language, **self.values)
        if self.advice_key is None:
            return sentence
        if not sentence.endswith((".", "!", "?")):
            sentence += "."  # the sentence may end with the driver's words
        return f"{sentence} {translate_with(self.advice_key, language, **self.advice_values)}"

    def __str__(self) -> str:
        return self.text("en")


# The explanation without a known advice; it names the database, the page does not.
UNUSABLE_DATABASE = N_("Cannot use the database {database}: {reason}")
UNUSABLE_DATABASE_ON_PAGE = N_("Cannot use the database: {reason}")

# Words of the PostgreSQL client library, and of a server that is starting or stopping, for a
# server that cannot be reached at the moment (lower case). A start then is worth trying again.
# Only a hint besides _transient(): a server may speak another language.
_UNREACHABLE = ("connection refused", "timeout expired", "timed out", "failed to resolve host",
                "could not translate host name", "name or service not known",
                "temporary failure in name resolution", "no route to host", "network is unreachable",
                "the database system is")
# A server shutting down (admin_shutdown, crash_shutdown) or not taking connections yet
# (cannot_connect_now); every SQLSTATE of class 08 is a connection exception.
_TRANSIENT_SQLSTATES = ("57P01", "57P02", "57P03")
# SQLite's primary result codes for a database that another connection keeps locked.
_SQLITE_BUSY_CODES = (5, 6)  # SQLITE_BUSY, SQLITE_LOCKED
_SQLITE_BUSY_WORDS = ("database is locked", "database table is locked")
_PLAIN_ROLE = re.compile(r"[a-z_][a-z0-9_$]*")
# What the driver quotes in its reason: a role, a database, a host ("..." or '...').
# A quoted part: "..." or '...', but not the apostrophe inside a word ("server's", "doesn't").
_QUOTED = re.compile(r"\"[^\"]*\"|(?<!\w)'[^']*'(?!\w)")


# libpq's words for a certificate or key of its own it cannot read (~/.postgresql, PGSSLCERT, PGSSLKEY,
# PGSSLROOTCERT): a problem of Flowyard's side that another try does not mend.
_CLIENT_FILES = ("could not open certificate file", "could not read certificate file", "could not load private key",
                 "certificate present, but not private key", "could not read root certificate file",
                 "private key file", "could not open private key")
CLIENT_FILES = N_("The PostgreSQL client cannot read its certificate or key: {reason}")
CLIENT_FILES_ADVICE = N_("The files are looked for in .postgresql in the home folder of the user Flowyard runs as (or "
                         "where PGSSLCERT, PGSSLKEY and PGSSLROOTCERT say): that user must be able to read them, or the "
                         "folder must not be there.")

CHECK_THE_SERVER = N_("Check that the database server runs, that its user and database exist and that "
                      "FLOWYARD_DATABASE_URL is right.")


def describe_database_error(url: str, error: BaseException) -> DatabaseUnavailable:
    """Why the database at `url` cannot be used, and what to do about it.

    Only here are the URL, the file system and the driver's message together; the driver alone
    says no more than "unable to open database file" or "connection refused". A problem
    without a known advice keeps the driver's message (its first line); the page gets it
    without PostgreSQL's names (_without_names)."""
    try:
        parsed = make_url(normalize_database_url(url))
    except ArgumentError:
        parsed = None
    reason = page_reason = database_error_text(error)
    problem = None
    if parsed is not None and parsed.get_backend_name() == "sqlite":
        problem = _sqlite_problem(parsed, error)
    elif parsed is not None:
        problem, page_reason = _postgres_problem(parsed, error), _without_names(reason, parsed)
    return problem or DatabaseUnavailable(UNUSABLE_DATABASE, {"database": redact_url(url), "reason": reason},
                                          page_key=UNUSABLE_DATABASE_ON_PAGE, page_values={"reason": page_reason})


def _without_names(reason: str, url: URL) -> str:
    """PostgreSQL's reason for a page open to anyone: without what it quotes (a role, a
    database, a host) and without the URL's host, port, user and database named unquoted."""
    reason = _QUOTED.sub(lambda quoted: quoted[0][0] + "..." + quoted[0][0], reason)
    names = {str(part) for part in (url.host, url.port, url.username, url.database) if part}
    for name in sorted(names, key=len, reverse=True):
        reason = re.sub(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", "...", reason)
    return reason


def _sqlite_problem(url: URL, error: BaseException) -> DatabaseUnavailable | None:
    """A folder that does not exist, a folder or file Flowyard may not write to, or a database
    that another program keeps locked past the busy timeout (worth trying again)."""
    filename = sqlite_filename(url)
    if filename is None:
        return None
    path = Path(os.path.abspath(filename))
    problem = _unwritable(path)
    if problem is None and _sqlite_busy(error):
        problem = DatabaseUnavailable(
            N_("The SQLite database {path} is busy: {reason}"), {"path": path, "reason": database_error_text(error)},
            advice_key=N_("Another program, or a second Flowyard, keeps it locked. If this does not pass, stop it."),
            retryable=True)
    return problem


def _sqlite_busy(error: BaseException) -> bool:
    cause = getattr(error, "orig", None) or error
    code = getattr(cause, "sqlite_errorcode", None)  # set by the sqlite3 module on its own errors
    if code is not None:
        return (code & 0xFF) in _SQLITE_BUSY_CODES  # the primary code of an extended one
    return any(words in str(cause).lower() for words in _SQLITE_BUSY_WORDS)


def _unwritable(path: Path) -> DatabaseUnavailable | None:
    """The folder of the SQLite database does not exist, or Flowyard may not write to it or to
    one of the database's files."""
    folder = path.parent
    if not folder.is_dir():
        return DatabaseUnavailable(N_("The folder {folder} of the SQLite database does not exist."),
                                   {"folder": folder},
                                   advice_key=N_("Create it, or set FLOWYARD_DATABASE_URL to another file."))
    if not hasattr(os, "getuid"):  # Windows, not a target platform: no user id to name
        return None
    # SQLite in WAL mode writes two more files next to the database, so the folder too must be
    # writable; a -wal or -shm file left by another user (a start with sudo) blocks it as well.
    for target, access in ((folder, os.W_OK | os.X_OK), (path, os.W_OK), (Path(f"{path}-wal"), os.W_OK),
                           (Path(f"{path}-shm"), os.W_OK)):
        if target.exists() and not os.access(target, access):
            user = {"uid": os.getuid(), "gid": os.getgid()}
            return DatabaseUnavailable(
                N_("Flowyard runs as user {uid}:{gid} and cannot write to {path}."), {**user, "path": target},
                advice_key=N_("Give that user write access, for example: sudo chown -R {uid}:{gid} {folder}"),
                advice_values={**user, "folder": folder})
    return None


def _transient(error: BaseException) -> bool:
    """A psycopg error of a connection that failed or was lost, or of a server that is starting
    or shutting down - while connecting or later (during a migration).

    libpq gives a failed connection no SQLSTATE, whether the server could not be reached or it
    refused the connection (starting up, too many clients, also a wrong password or a database
    that does not exist yet), in whatever language the server speaks - so this, not the words,
    says that another try makes sense."""
    import psycopg  # only here: a SQLite instance never needs the PostgreSQL driver

    cause = getattr(error, "orig", None)
    if not isinstance(cause, psycopg.Error):
        return False
    sqlstate = getattr(cause, "sqlstate", None) or ""
    if sqlstate.startswith("08") or sqlstate in _TRANSIENT_SQLSTATES:
        return True
    if getattr(error, "connection_invalidated", False):  # SQLAlchemy saw the connection go
        return True
    # Raised while connecting: SQLAlchemy has no statement for it.
    return isinstance(cause, psycopg.OperationalError) and not sqlstate and getattr(error, "statement", None) is None


def _postgres_problem(url: URL, error: BaseException) -> DatabaseUnavailable | None:
    """A role without the right to create tables (PostgreSQL 15 took it from everybody in the
    schema public), or a server that does not accept the connection now."""
    message = database_error_text(error)
    lowered = message.lower()
    if "permission denied for schema public" in lowered:
        user = _role(url)  # on the page too: the owner copies the GRANT from it
        return DatabaseUnavailable(
            N_("The PostgreSQL user {user} may not create tables in the schema public."), {"user": user},
            advice_key=N_("On PostgreSQL 15 and newer run: GRANT CREATE ON SCHEMA public TO {user};"),
            advice_values={"user": user})
    if any(words in lowered for words in _CLIENT_FILES):  # the client's own files, not the server (the owner, 2. 12.)
        return DatabaseUnavailable(
            CLIENT_FILES, {"reason": message}, advice_key=CLIENT_FILES_ADVICE,
            page_key=CLIENT_FILES, page_values={"reason": _without_names(message, url)})
    if _transient(error) or any(words in lowered for words in _UNREACHABLE):
        # 'connection failed: connection to server at "host", port 5432 failed: Connection refused'
        reason = message.rsplit(" failed: ", 1)[-1].removeprefix("FATAL:").strip()
        return DatabaseUnavailable(
            N_("PostgreSQL at {host}:{port} does not accept the connection yet: {reason}"),
            {"host": url.host or "localhost", "port": url.port or PG_DEFAULT_PORT, "reason": reason},
            advice_key=CHECK_THE_SERVER,
            retryable=True, page_key=N_("PostgreSQL does not accept the connection yet: {reason}"),
            page_values={"reason": _without_names(reason, url)})
    return None


def comes_back(error: BaseException) -> bool:
    """Whether the same work may do in a while: no connection was free, SQLite is locked by another writer, PostgreSQL
    restarts or the network blinked, two transactions waited for each other."""
    if isinstance(error, PoolTimeout):
        return True
    return isinstance(error, DBAPIError) and (
        _sqlite_busy(error) or _transient(error) or getattr(error.orig, "sqlstate", None) in ("40001", "40P01")
        or any(words in database_error_text(error).lower() for words in _UNREACHABLE))


def _role(url: URL) -> str:
    """The role the client signs in as (the URL's, else PGUSER, else the operating system's
    user, as libpq does), quoted for SQL when it needs to be."""
    try:
        name = url.username or os.environ.get("PGUSER") or getpass.getuser()
    except OSError:  # no name for this process's user id: the reader fills it in
        return "<user>"
    return name if _PLAIN_ROLE.fullmatch(name) else '"' + name.replace('"', '""') + '"'


def is_there(kind: Any, **more: Any) -> Callable[[Session, Any], bool]:
    """For Database.insist: whether the row of `kind` it made, by the number it gave, is kept, with these values too (SQLite
    gives the number of a row that was rolled back again)."""
    return lambda db, number: number is not None and db.scalar(select(kind.id).filter_by(id=number, **more)) is not None


class Away:
    """What the threads that ask the database every second say while it is away: one line when it goes, one a minute, one
    when it is back (audit of 24. 12.: 30 MB of tracebacks in ten minutes, and what the log held before was gone)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.since: float | None = None
        self.said = 0.0

    def tells(self, error: Exception) -> bool:
        """Whether the error is a database that is away, told here; any other the caller logs itself."""
        if not comes_back(error):
            return False
        now = time.monotonic()
        with self.lock:
            due = self.since is None or now - self.said >= SAY_EVERY
            if due:
                self.since, self.said = self.since or now, now
        if due:
            log.warning("The database cannot be used now: %s", database_error_text(error))
        return True

    def works(self) -> None:
        """Told by who has just asked it. Within a second of the first failure that began before it, on a connection there
        was: the next one tells."""
        if self.since is None or time.monotonic() - self.since < 1:
            return
        with self.lock:
            since, self.since = self.since, None
        if since is not None:
            log.warning("The database can be used again, after %d s", time.monotonic() - since)


class Database:
    """Owns the engine and the session factory. One instance per app."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.away = Away()
        self._use_engine(DEFAULT_POOL_SIZE, True)
        self.backend: Literal["sqlite", "postgresql"] = self.engine.dialect.name  # type: ignore[assignment]
        self._swapping = threading.Lock()

    def _use_engine(self, pool_size: int, pooled: bool) -> None:
        """A new engine for the URL and the sessions made from now on."""
        self.engine = make_engine(self.url, pool_size=pool_size, pooled=pooled)
        self.pooled, self.pool_size = pooled, pool_size
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    def reconfigure(self, *, pool_size: int, pooled: bool) -> None:
        """PostgreSQL's pool changed (Settings → Database; plan 56): a new engine takes the next sessions; the old
        pool's free connections close now, the lent ones as they come back."""
        if self.backend != "postgresql":
            return
        with self._swapping:  # two changes at once: one after the other, each old engine disposed (review, M12)
            if (pool_size, pooled) == (self.pool_size, self.pooled):
                return
            old = self.engine
            self._use_engine(pool_size, pooled)
            old.dispose()

    @contextmanager
    def session(self) -> Iterator[Session]:
        """A session that commits when the block ends normally and rolls back on any error."""
        session = self._sessions()
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def insist(self, work: Callable[[Session], Given], seconds: float = INSIST_SECONDS, *,
               kept: Callable[[Session, Given], bool] | None = None) -> Given:
        """What `work` gives in a session of its own, tried again while the database is away (comes_back): what a run has
        to write (audit of 24. 12.: a second without the database broke every run that went on). `kept(db, given)`: for
        what must not be done twice, whether what the try before gave is there after all: a connection may be lost between
        a commit and its answer."""
        end, wait, tried = time.monotonic() + seconds, 0.2, []
        while True:
            try:
                with self.session() as db:
                    if tried and kept is not None and kept(db, tried[0]):
                        return tried[0]
                    tried[:] = [work(db)]
                return tried[0]
            except Exception as error:
                if not comes_back(error) or time.monotonic() + wait > end:
                    raise
            time.sleep(wait)
            wait = min(2.0, wait * 1.5)

    @contextmanager
    def quick_session(self) -> Iterator[Session]:
        """A session that waits for a lock at most QUICK_WAIT_MS, for a write that may be skipped
        when the database is busy. Commits when the block ends; errors (also "locked") pass
        through to the caller, which drops them.

        SQLite: the busy timeout belongs to the connection, which goes back to the pool and is
        handed out again, so it is set on the driver connection and put back before the
        connection is returned. PostgreSQL: SET LOCAL ends with the transaction by itself."""
        with self.engine.connect() as connection:
            driver = connection.connection.dbapi_connection if self.backend == "sqlite" else None
            if driver is not None:
                driver.execute(f"PRAGMA busy_timeout={QUICK_WAIT_MS}")
            try:
                with self._sessions(bind=connection) as session:
                    if driver is None:
                        session.execute(text(f"SET LOCAL lock_timeout = '{QUICK_WAIT_MS}ms'"))
                    yield session
                    session.commit()
            finally:
                if driver is not None:
                    driver.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")

    def pool_status(self) -> dict[str, Any] | None:
        """PostgreSQL's pool for Settings → Database (plan 56): connections lent now, open, the most; {"pooled":
        False} without a pool; None for SQLite (a file: no pool to speak of)."""
        if self.backend != "postgresql":
            return None
        if not self.pooled:
            return {"pooled": False}
        pool = self.engine.pool
        return {"pooled": True, "in_use": pool.checkedout(), "open": pool.checkedout() + pool.checkedin(),
                "size": pool.size()}

    def dispose(self) -> None:
        self.engine.dispose()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *_error: object) -> None:
        self.dispose()


def clock(session: Session) -> datetime:
    """Now, by the clock every server of the database shares: PostgreSQL's; SQLite's servers are one machine."""
    return session.scalar(select(func.clock_timestamp())) if session.get_bind().dialect.name == "postgresql" else utcnow()


def begin_writing(session: Session) -> bool:
    """SQLite, whose SELECT ... FOR UPDATE locks nothing: begin the session's transaction as one that writes, if it is not
    yet. Whoever else writes waits for its end, and what is read after it is still so when it writes (else "database is
    locked" at once, when somebody else wrote in between). Whether it is SQLite."""
    if session.get_bind().dialect.name != "sqlite":
        return False
    connection = session.connection()
    if not connection.connection.dbapi_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")  # not past SQLAlchemy: comes_back() knows its errors
    return True


@contextmanager
def savepoint(session: Session) -> Iterator[None]:
    """A SAVEPOINT inside the session's transaction: an error in the block (a unique key that
    another request took meanwhile) undoes only the block's writes, and the session goes on.

    SQLite: pysqlite opens its transaction only before a write, and a SAVEPOINT outside a
    transaction is a transaction of its own that RELEASE commits - also when the session's
    transaction is rolled back afterwards - so the transaction is begun first."""
    begin_writing(session)
    with session.begin_nested():
        yield


def added(session: Session, row: Any) -> bool:
    """The row added; False when another request made one like it meanwhile (a unique key): the session goes on, and the
    caller reads that one."""
    try:
        with savepoint(session):
            session.add(row)
            session.flush()
    except IntegrityError:
        return False
    return True


def removed(session: Session, row: Any) -> bool:
    """The row deleted; False when another request deleted it meanwhile (a double click): nobody is told of it twice."""
    kind = type(row)
    return bool(session.execute(delete(kind).where(*(column == getattr(row, column.key) for column in inspect(kind).primary_key))).rowcount)


WAYS_OF_SIGNING_IN = 704_118_210  # what hold() may hold: any number, none of them twice (dbmigrate has one too)


def hold(session: Session, number: int, *, shared: bool = False) -> None:
    """Hold what `number` stands for until the transaction ends, together with others (`shared`) or alone: who changes
    it waits for those under way, and they for the change. What the session knows is read again after it. PostgreSQL: an
    advisory lock; SQLite: its one write lock."""
    session.flush()
    if not begin_writing(session):
        take = func.pg_advisory_xact_lock_shared if shared else func.pg_advisory_xact_lock
        session.execute(select(take(number)))
    session.expire_all()


def lock_row(session: Session, obj) -> None:
    """Serialize concurrent read-check-write sequences on one row, then re-read it."""
    begin_writing(session)
    session.refresh(obj, with_for_update=True)
