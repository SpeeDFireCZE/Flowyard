# SPDX-License-Identifier: AGPL-3.0-or-later
"""Database layer: engines, sessions, UTC datetimes, row locks, why a database cannot be used."""
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError, StatementError

from flowyard.config import load_settings
from flowyard.db import (PG_CONNECT_TIMEOUT_SECONDS, DatabaseUnavailable, added, comes_back, describe_database_error,
                         lock_row, make_engine)
from flowyard.dbmigrate import upgrade_to_head
from flowyard.models import User
from flowyard.web import create_app
from tests._speed import slower
from tests.conftest import write_lock


def add_user(db, email="ann@example.com", **fields):
    with db.session() as session:
        user = User(email=email, name="Ann", **fields)
        session.add(user)
    return user


def test_backend_matches_url(database, request):
    expected = {"sqlite": "sqlite", "postgres": "postgresql"}[request.config.getoption("--db")]
    assert database.backend == expected


def test_plain_postgresql_url_uses_psycopg():
    engine = make_engine("postgresql://someone@localhost:5432/nothing")
    assert engine.dialect.driver == "psycopg"
    engine.dispose()


def test_sqlite_pragmas(database):
    if database.backend != "sqlite":
        pytest.skip("SQLite only")
    with database.engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert conn.execute(text("PRAGMA busy_timeout")).scalar() == 5000


def test_session_commits_on_success(database):
    add_user(database)
    with database.session() as session:
        assert session.scalar(select(User.email)) == "ann@example.com"


def test_session_rolls_back_on_error(database):
    with pytest.raises(RuntimeError):
        with database.session() as session:
            session.add(User(email="ann@example.com", name="Ann"))
            session.flush()
            raise RuntimeError("boom")
    with database.session() as session:
        assert session.scalar(select(User)) is None


def test_utc_datetime_roundtrip(database):
    plus_two = timezone(timedelta(hours=2))
    add_user(database, created_at=datetime(2026, 1, 1, 12, 0, tzinfo=plus_two))
    with database.session() as session:
        created = session.scalar(select(User.created_at))
    assert created == datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    assert created.utcoffset() == timedelta(0)


def test_naive_datetime_rejected(database):
    with pytest.raises((ValueError, StatementError)) as err:
        add_user(database, created_at=datetime(2026, 1, 1, 12, 0))
    assert "naive" in str(err.value)


def test_email_unique(database):
    add_user(database)
    with pytest.raises(IntegrityError):
        add_user(database)


def test_an_error_says_no_value_of_its_statement(database):
    """They are people's data, and the log keeps the traceback of an error nothing caught (audit of 24. 12.)."""
    with pytest.raises(Exception) as refused, database.session() as db:
        db.execute(text("INSERT INTO nowhere (email) VALUES (:email)"), {"email": "ada@example.com"})
    assert "nowhere" in str(refused.value) and "ada@example.com" not in str(refused.value)


def test_lock_row_serializes(database):
    add_user(database)
    locked = threading.Event()
    seen = {}

    def first():
        with database.session() as session:
            user = session.scalar(select(User))
            lock_row(session, user)
            locked.set()
            time.sleep(0.5)
            user.name = "Changed by first"

    def second():
        locked.wait(5)
        with database.session() as session:
            user = session.scalar(select(User))
            lock_row(session, user)
            seen["name"] = user.name

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert seen["name"] == "Changed by first"


def test_a_row_another_request_made_meanwhile_is_not_added_and_the_session_goes_on(database):
    add_user(database)
    with database.session() as session:
        assert not added(session, User(email="ann@example.com", name="Another Ann"))
        assert added(session, User(email="bob@example.com", name="Bob"))
    with database.session() as session:
        assert set(session.scalars(select(User.name))) == {"Ann", "Bob"}


def test_a_transaction_that_waited_in_vain_to_write_is_worth_another_try(database):
    """SQLite's write lock is asked for by itself, before the first write (begin_writing); db.comes_back must know that
    error too, or a run that meets another writer there breaks and a page says "server error" instead of "busy"."""
    if database.backend != "sqlite":
        pytest.skip("SQLite only")
    with write_lock(database, "users", 1), pytest.raises(OperationalError) as refused, database.quick_session() as session:
        added(session, User(email="ann@example.com", name="Ann"))
    assert comes_back(refused.value)


def _lock_wait(database, session):
    """The connection's lock wait as the backend reports it, and the driver connection."""
    query = "PRAGMA busy_timeout" if database.backend == "sqlite" else "SHOW lock_timeout"
    return session.execute(text(query)).scalar(), session.connection().connection.dbapi_connection


def test_quick_session_waits_briefly_and_hands_back_the_long_wait(database):
    short, long = {"sqlite": (200, 5000), "postgresql": ("200ms", "0")}[database.backend]
    with database.quick_session() as session:
        wait, quick_connection = _lock_wait(database, session)
    assert wait == short
    # Pooled connections are reused: the next ordinary session gets the same one, with the long wait.
    with database.session() as session:
        wait, connection = _lock_wait(database, session)
    assert (connection is quick_connection, wait) == (True, long)
    with pytest.raises(RuntimeError), database.quick_session():
        raise RuntimeError("boom")
    with database.session() as session:
        assert _lock_wait(database, session)[0] == long


def test_quick_session_commits(database):
    with database.quick_session() as session:
        session.add(User(email="ann@example.com", name="Ann"))
    with database.session() as session:
        assert session.scalar(select(User.email)) == "ann@example.com"


def test_quick_session_gives_up_fast(database):
    add_user(database)
    with database.session() as session:
        user_id = session.scalar(select(User.id))

    def rename() -> None:
        with database.quick_session() as session:
            session.execute(update(User).where(User.id == user_id).values(name="Changed"))

    # A write stuck on the lock fails the test after 10 s; leaving the executor (after the lock is
    # gone) waits for it, so nothing hangs.
    with ThreadPoolExecutor(1) as worker, write_lock(database, "users", user_id):
        started = time.monotonic()
        with pytest.raises(OperationalError):
            worker.submit(rename).result(timeout=10)
        assert time.monotonic() - started < 1 * slower()
    with database.session() as session:
        assert session.scalar(select(User.name)) == "Ann"


# Why the database cannot be used: an explanation and an advice instead of the driver's words.

PASSWORD = "url-password-never-shown"
# The neutral sentence of a PostgreSQL that may come up by itself: not reachable, refusing the
# role or the password, without the database yet, starting or stopping.
NOT_ACCEPTING = "PostgreSQL at {host}:{port} does not accept the connection yet: {reason}"


def _start(tmp_path, url) -> DatabaseUnavailable:
    """create_app on a database URL; the DatabaseUnavailable it raises."""
    settings = load_settings({"FLOWYARD_DATA_DIR": str(tmp_path / "data"), "FLOWYARD_DATABASE_URL": url})
    with pytest.raises(DatabaseUnavailable) as raised:
        create_app(settings)
    return raised.value


def _texts(error: DatabaseUnavailable) -> tuple[str, str]:
    """The explanation in English (str) and in Czech; neither ever holds the URL's password."""
    english, czech = str(error), error.text("cs")
    assert PASSWORD not in english + czech
    assert czech != english
    return english, czech


def test_postgres_engine_has_connect_timeout(monkeypatch):
    seen = []
    monkeypatch.setattr("flowyard.db.create_engine", lambda url, **kwargs: seen.append(kwargs) or "engine")
    assert make_engine("postgresql://someone@localhost:5432/nothing") == "engine"
    assert seen[0]["connect_args"]["connect_timeout"] == PG_CONNECT_TIMEOUT_SECONDS == 10
    make_engine("postgresql://someone@localhost:5432/nothing?connect_timeout=3")  # the URL's own value stays
    assert "connect_timeout" not in seen[1].get("connect_args", {})


def test_unreachable_postgres_fails_within_seconds(request, tmp_path):
    if request.config.getoption("--db") != "postgres":
        pytest.skip("PostgreSQL runs only: it waits for the connect timeout")
    started = time.monotonic()
    error = _start(tmp_path, f"postgresql://fyuser:{PASSWORD}@10.255.255.1:5432/x")
    assert time.monotonic() - started < 15 * slower()
    assert error.retryable
    for shown in _texts(error):
        assert "10.255.255.1:5432" in shown and "FLOWYARD_DATABASE_URL" in shown


@pytest.mark.parametrize(("host", "reason"), [("127.0.0.1:1", "Connection refused"),
                                              ("flowyard-no-such-host.invalid:5432", "resolve host")])
def test_postgres_that_cannot_be_reached_is_worth_retrying(tmp_path, host, reason):
    error = _start(tmp_path, f"postgresql://nobody:{PASSWORD}@{host}/nothing")
    assert (error.key, error.retryable) == (NOT_ACCEPTING, True)
    for shown in _texts(error):
        assert host in shown and reason in shown and "FLOWYARD_DATABASE_URL" in shown


def test_missing_sqlite_folder_is_explained(tmp_path):
    folder = tmp_path / "missing" / "deeper"
    error = _start(tmp_path, f"sqlite:///{folder / 'flowyard.db'}")
    assert (error.key, error.retryable) == ("The folder {folder} of the SQLite database does not exist.", False)
    assert error.advice_key == "Create it, or set FLOWYARD_DATABASE_URL to another file."
    for shown in _texts(error):
        assert str(folder) in shown and "FLOWYARD_DATABASE_URL" in shown


@pytest.mark.parametrize("locked", ["folder", "file"])
def test_unwritable_sqlite_folder_is_explained(tmp_path, locked):
    if os.geteuid() == 0:
        pytest.skip("root may write anywhere")
    folder = tmp_path / "database"
    folder.mkdir()
    path = folder / "flowyard.db"
    url = f"sqlite:///{path}"
    if locked == "file":
        upgrade_to_head(url)  # an existing database in a folder Flowyard may write to
        path.chmod(0o400)
    else:
        folder.chmod(0o500)
    try:
        error = _start(tmp_path, url)
    finally:
        folder.chmod(0o700)
    user = f"{os.getuid()}:{os.getgid()}"
    assert (error.key, error.retryable) == ("Flowyard runs as user {uid}:{gid} and cannot write to {path}.", False)
    for shown in _texts(error):
        assert user in shown and str(path if locked == "file" else folder) in shown
        assert f"sudo chown -R {user} {folder}" in shown


def test_schema_permission_gives_grant_advice():
    import psycopg

    cause = psycopg.errors.InsufficientPrivilege("permission denied for schema public\nLINE 1: CREATE TABLE users")
    error = describe_database_error(f"postgresql+psycopg://fyuser:{PASSWORD}@postgres:5432/flowyard",
                                    ProgrammingError("CREATE TABLE users (id INTEGER)", None, cause))
    assert error.advice_key == "On PostgreSQL 15 and newer run: GRANT CREATE ON SCHEMA public TO {user};"
    assert not error.retryable
    for shown in _texts(error):
        assert "GRANT CREATE ON SCHEMA public TO fyuser;" in shown


def test_other_database_errors_keep_the_driver_message():
    import psycopg

    cause = psycopg.errors.UndefinedTable('relation "nothing" does not exist')
    error = describe_database_error(f"postgresql://fyuser:{PASSWORD}@postgres:5432/flowyard",
                                    ProgrammingError("SELECT 1 FROM nothing", None, cause))
    assert (error.advice_key, error.retryable) == (None, False)
    for shown in _texts(error):
        assert 'relation "nothing" does not exist' in shown and "fyuser:***@postgres:5432/flowyard" in shown


def _connect_error(message: str, statement: str | None = None) -> OperationalError:
    """What SQLAlchemy raises when psycopg fails: libpq gives no SQLSTATE for a failed connection,
    also when the server refused it; a failure while connecting has no statement."""
    import psycopg

    return OperationalError(statement, None, psycopg.OperationalError(message))


def test_failed_connection_is_worth_retrying_in_any_language():
    """A server speaking German: no English words to recognise, still a connection that failed."""
    message = ('connection failed: Verbindung zum Server auf "db.example.com" (10.0.0.5), Port 5433 '
               "fehlgeschlagen: FATAL:  das Datenbanksystem startet")
    error = describe_database_error(f"postgresql://fyuser:{PASSWORD}@db.example.com:5433/flowyard",
                                    _connect_error(message))
    assert (error.key, error.retryable) == (NOT_ACCEPTING, True)
    assert error.values["host"] == "db.example.com" and error.values["port"] == "5433"
    for shown in _texts(error):
        assert "das Datenbanksystem startet" in shown and "FLOWYARD_DATABASE_URL" in shown


def test_a_client_certificate_that_cannot_be_read_is_said_not_retried():
    """The owner, 2. 12.: libpq could not read ~/.postgresql/postgresql.crt (the server is fine): no "does not accept
    the connection yet", and no endless retry, but what to check on Flowyard's side."""
    message = 'connection failed: could not open certificate file "/root/.postgresql/postgresql.crt": Permission denied'
    error = describe_database_error(f"postgresql://fyuser:{PASSWORD}@db.example.com:5433/flowyard",
                                    _connect_error(message))
    assert (error.key, error.retryable) == ("The PostgreSQL client cannot read its certificate or key: {reason}", False)
    assert error.advice_key == ("The files are looked for in .postgresql in the home folder of the user Flowyard runs "
                                "as (or where PGSSLCERT, PGSSLKEY and PGSSLROOTCERT say): that user must be able to "
                                "read them, or the folder must not be there.")
    for shown in _texts(error):
        assert "Permission denied" in shown


def test_query_error_without_sqlstate_is_not_taken_for_a_failed_connection():
    error = describe_database_error(f"postgresql://fyuser:{PASSWORD}@postgres:5432/flowyard",
                                    _connect_error("Fehler beim Lesen der Antwort", statement="SELECT 1"))
    assert (error.key, error.retryable) == ("Cannot use the database {database}: {reason}", False)


@pytest.mark.parametrize("message", [
    'connection failed: connection to server at "10.0.0.5", port 5432 failed: FATAL:  password authentication '
    'failed for user "flowyard"',
    'connection failed: connection to server at "10.0.0.5", port 5432 failed: FATAL:  database "flowyard" does not exist',
], ids=["wrong-password", "no-database-yet"])
def test_refused_role_or_missing_database_is_said_neutrally_and_retried(message):
    """libpq gives these no SQLSTATE either; the init scripts of a PostgreSQL started later may
    create the role and the database after Flowyard asked, so another try makes sense - and
    "cannot reach" would name the wrong cause."""
    error = describe_database_error(f"postgresql://flowyard:{PASSWORD}@db.example.com:5432/flowyard",
                                    _connect_error(message))
    assert (error.key, error.retryable) == (NOT_ACCEPTING, True)
    english, _czech = _texts(error)
    assert english.startswith("PostgreSQL at db.example.com:5432 does not accept the connection yet: ")
    assert message.rsplit("FATAL:  ", 1)[1] in english


def _lost(cause: Exception, *, invalidated: bool = False) -> OperationalError:
    """What SQLAlchemy raises when the server goes away while a statement runs (a migration)."""
    return OperationalError("CREATE TABLE users (id INTEGER)", None, cause, connection_invalidated=invalidated)


def _transient_postgres_errors():
    import psycopg

    return [
        _lost(psycopg.errors.AdminShutdown("terminating connection due to administrator command")),  # 57P01
        _lost(psycopg.errors.CrashShutdown("terminating connection due to crash of another server process")),
        _lost(psycopg.errors.CannotConnectNow("the database system is shutting down")),  # 57P03
        _lost(psycopg.errors.ConnectionFailure("could not send data to server")),  # class 08
        _lost(psycopg.OperationalError("consuming input failed: server closed the connection unexpectedly"),
              invalidated=True),  # no SQLSTATE: SQLAlchemy says the connection is gone
    ]


@pytest.mark.parametrize("index", range(5), ids=["57P01", "57P02", "57P03", "class-08", "invalidated"])
def test_connection_lost_after_connecting_is_worth_retrying(index):
    """A PostgreSQL restarting while Flowyard migrates: the steps of one run share one transaction,
    so the cut-off run leaves the revision it started from and starting again begins there - before
    01b the exit and Docker's restart did that."""
    error = describe_database_error(f"postgresql://fyuser:{PASSWORD}@postgres:5432/flowyard",
                                    _transient_postgres_errors()[index])
    assert (error.key, error.retryable) == (NOT_ACCEPTING, True)
    for shown in _texts(error):
        assert "postgres:5432" in shown


def test_other_errors_with_a_sqlstate_are_not_retried():
    import psycopg

    error = describe_database_error(f"postgresql://fyuser:{PASSWORD}@postgres:5432/flowyard",
                                    _lost(psycopg.errors.DiskFull("could not extend file: No space left on device")))
    assert (error.key, error.retryable) == ("Cannot use the database {database}: {reason}", False)


def _locked_sqlite_error(path) -> OperationalError:
    """A real "database is locked": another connection holds the write lock, this one waits 0 s."""
    from sqlalchemy import create_engine

    holder, waiter = (create_engine(f"sqlite:///{path}", connect_args={"timeout": 0}) for _ in range(2))
    try:
        with holder.connect() as locked:
            locked.exec_driver_sql("BEGIN EXCLUSIVE")
            with pytest.raises(OperationalError) as raised, waiter.connect() as connection:
                connection.exec_driver_sql("CREATE TABLE t (x INTEGER)")
            locked.exec_driver_sql("ROLLBACK")
    finally:
        holder.dispose()
        waiter.dispose()
    return raised.value


def test_locked_sqlite_database_is_worth_retrying(tmp_path):
    """Another program (or a second Flowyard) holds the lock past the busy timeout: it passes."""
    path = tmp_path / "flowyard.db"
    for error in (_locked_sqlite_error(path), _lost(sqlite3.OperationalError("database is locked"))):
        explained = describe_database_error(f"sqlite:///{path}", error)
        assert (explained.key, explained.retryable) == ("The SQLite database {path} is busy: {reason}", True)
        for shown in _texts(explained):
            assert str(path) in shown and "database is locked" in shown


def test_connection_error(database_url, tmp_path):
    """None while the database answers; otherwise the exception, which says why (for the page)."""
    from flowyard.dbmigrate import connection_error

    assert connection_error(database_url) is None
    refused = connection_error("postgresql://nobody@127.0.0.1:1/nothing")
    assert "Connection refused" in str(refused)
    assert describe_database_error("postgresql://nobody@127.0.0.1:1/nothing", refused).retryable
    missing = tmp_path / "missing"
    assert describe_database_error(f"sqlite:///{missing / 'flowyard.db'}",
                                   connection_error(f"sqlite:///{missing / 'flowyard.db'}")).values == {
        "folder": str(missing)}


def test_a_quoted_part_is_hidden_but_an_apostrophe_in_a_word_is_no_quote():
    """Left from the 01b review: "server's" started a quote that ran to the next apostrophe."""
    from sqlalchemy.engine import make_url

    from flowyard.db import _without_names

    reason = """the server's certificate doesn't match "db.internal" (role 'olivia')"""
    shown = _without_names(reason, make_url("postgresql://someone@elsewhere/flowyard"))
    assert shown == """the server's certificate doesn't match "..." (role '...')"""


def test_sqlite_held_by_another_writer_is_not_back_yet(tmp_path):
    """Left from the 01b review: SELECT 1 does not see a write lock in WAL mode, so the outage page
    stopped, the start failed on the lock after 5 s, and the page came back every 15 s."""
    import sqlite3

    from flowyard.dbmigrate import connection_error

    path = tmp_path / "flowyard.db"
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("PRAGMA journal_mode=WAL")
    holder.execute("CREATE TABLE t (x)")
    holder.execute("BEGIN IMMEDIATE")
    try:
        assert connection_error(f"sqlite:///{path}") is not None
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert connection_error(f"sqlite:///{path}") is None


def test_sqlite_lends_a_connection_to_every_run_at_once(tmp_path):
    """Review of plans 74-75, M6: up to 256 runs at once and the pages; SQLAlchemy's default pool for a file (5 and 10
    more) made the 16th wait 30 s and fail. SQLite's own lock orders the writes."""
    import threading

    from flowyard.db import make_engine

    engine = make_engine(f"sqlite:///{tmp_path / 'many.db'}")
    held = []
    try:
        taking = threading.Thread(target=lambda: held.extend(engine.connect() for _ in range(40)), daemon=True)
        taking.start()
        taking.join(5)
        assert len(held) == 40
    finally:
        for connection in held:
            connection.close()
        engine.dispose()
