# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared test fixtures. The whole suite runs against SQLite (default) or PostgreSQL:

    pytest                      # SQLite, a fresh file for every test
    pytest --db=postgres        # temporary database flowyard_test_<random> on host "postgres"
    FLOWYARD_TEST_DB=postgres pytest

PostgreSQL uses the host and user of FLOWYARD_TEST_PG_HOST and FLOWYARD_TEST_PG_USER (or of .test.env) and the
password from PGPASSFILE (libpq reads it; it is never
put in a URL or printed). The temporary database is created once per run, its "public"
schema is emptied before every test, and the database is dropped at the end, also on failure.

Every test runs with HOME in a temporary folder and without the FLOWYARD_* variables of the
shell (FLOWYARD_TEST_* stay: they configure the suite). A run in which a test created the
real ~/.flowyard fails.
"""
from __future__ import annotations

import os
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

REAL_HOME = Path.home()  # captured at import time, before any test points HOME elsewhere
REAL_FLOWYARD_DIR = REAL_HOME / ".flowyard"
REAL_FLOWYARD_DIR_EXISTED = REAL_FLOWYARD_DIR.exists()
# The PostgreSQL server of this machine's tests, in the untracked file .test.env beside the tests (KEY=value lines:
# FLOWYARD_TEST_PG_HOST, FLOWYARD_TEST_PG_USER, PGPASSFILE); what the environment already says wins. Without it:
# localhost, user postgres, and libpq's own ways to a password (PGPASSFILE, ~/.pgpass).
LOCAL_ENV_FILE = Path(__file__).resolve().parent.parent / ".test.env"


def _local_env() -> dict[str, str]:
    if not LOCAL_ENV_FILE.exists():
        return {}
    pairs = (line.split("=", 1) for line in LOCAL_ENV_FILE.read_text(encoding="utf-8").splitlines()
             if "=" in line and not line.lstrip().startswith("#"))
    return {key.strip(): value.strip() for key, value in pairs}


LOCAL_ENV = _local_env()
for _key in ("FLOWYARD_TEST_PG_HOST", "FLOWYARD_TEST_PG_USER"):
    if _key in LOCAL_ENV:
        os.environ.setdefault(_key, LOCAL_ENV[_key])


def use_local_pgpass() -> None:
    """The password file .test.env names, for a test that reaches the server (the others never see it)."""
    if "PGPASSFILE" in LOCAL_ENV:
        os.environ.setdefault("PGPASSFILE", LOCAL_ENV["PGPASSFILE"])


PG_NAME_PATTERN = re.compile(r"flowyard_test_[a-z0-9_]{1,40}")


def pytest_addoption(parser):
    parser.addoption("--db", default=os.environ.get("FLOWYARD_TEST_DB", "sqlite"),
                     choices=["sqlite", "postgres"], help="database backend for the suite")


def pytest_report_header(config):
    return f"flowyard test database: {config.getoption('--db')}"


@pytest.fixture(autouse=True)
def _no_built_editor(monkeypatch, tmp_path_factory):
    """The tests do not depend on whether the editor happens to be built on this machine: by
    default it is not (a test that needs it gives web/editor.py a manifest of its own)."""
    try:
        from flowyard.web import editor
    except ImportError:  # tests/test_isolation.py runs this conftest where flowyard is not importable
        return
    monkeypatch.setattr(editor, "MANIFEST", tmp_path_factory.getbasetemp() / "no-editor" / "manifest.json")


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch, tmp_path_factory):
    """A temporary HOME and none of the shell's FLOWYARD_* variables (FLOWYARD_TEST_* stay)."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    for name in list(os.environ):
        if name.startswith("FLOWYARD_") and not name.startswith("FLOWYARD_TEST_"):
            monkeypatch.delenv(name)


def _real_flowyard_dir_created() -> bool:
    return not REAL_FLOWYARD_DIR_EXISTED and REAL_FLOWYARD_DIR.exists()


def pytest_sessionfinish(session):
    if session.exitstatus == pytest.ExitCode.OK and _real_flowyard_dir_created():
        session.exitstatus = pytest.ExitCode.TESTS_FAILED  # an interrupted or failed run keeps its own code


def pytest_terminal_summary(terminalreporter):
    if _real_flowyard_dir_created():
        terminalreporter.section("test isolation", red=True)
        terminalreporter.write_line(f"a test created ~/.flowyard ({REAL_FLOWYARD_DIR}): "
                                    "it must use a temporary folder", red=True, bold=True)


def _pg_host() -> str:
    return os.environ.get("FLOWYARD_TEST_PG_HOST", "localhost")


def _pg_user() -> str:
    return os.environ.get("FLOWYARD_TEST_PG_USER", "postgres")


def pg_password() -> str:
    """The test server's password, from the file PGPASSFILE names (never printed): for a test whose credential or
    form carries a password of its own."""
    for line in Path(os.environ.get("PGPASSFILE", "/nonexistent")).read_text(encoding="utf-8").splitlines():
        parts = line.strip().split(":", 4)
        if len(parts) == 5 and parts[0] in (_pg_host(), "*") and parts[3] in (_pg_user(), "*"):
            return parts[4]
    raise LookupError("no password of the tests' PostgreSQL server in PGPASSFILE")


def pg_admin_url() -> str:
    return f"postgresql+psycopg://{_pg_user()}@{_pg_host()}:5432/postgres"


def _pg_dsn(dbname: str) -> str:
    return f"host={_pg_host()} port=5432 user={_pg_user()} dbname={dbname} connect_timeout=10"


@pytest.fixture(scope="session")
def _postgres_database(request):
    """Name of the run's temporary PostgreSQL database (None on SQLite runs)."""
    if request.config.getoption("--db") != "postgres":
        yield None
        return
    import psycopg

    use_local_pgpass()
    name = os.environ.get("FLOWYARD_TEST_PG_DBNAME") or f"flowyard_test_{secrets.token_hex(6)}"
    if not PG_NAME_PATTERN.fullmatch(name):
        raise pytest.UsageError(f"refusing to use database name {name!r}")
    with psycopg.connect(_pg_dsn("postgres"), autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name
    finally:
        with psycopg.connect(_pg_dsn("postgres"), autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="session", autouse=True)
def _sqlite_without_waiting_for_the_disk():
    """A test's SQLite file is thrown away after it: no wait for the disk at each commit (the owner, 7. 12.: the suite
    was slow). Tests only; Flowyard itself keeps SQLite's default."""
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    def without_sync(connection, _record) -> None:
        if type(connection).__module__.startswith("sqlite3"):
            cursor = connection.cursor()
            cursor.execute("PRAGMA synchronous=OFF")
            cursor.close()

    event.listen(Engine, "connect", without_sync)
    yield
    event.remove(Engine, "connect", without_sync)


# The tests that depend on the database engine (SQL that differs, locks, migrations, dumps, the order of text): run on
# PostgreSQL too by ./run_tests.sh (-m database); the rest on SQLite only, the whole suite on both with --full, before
# a release (the owner, 7. 12., as Jellyscope does). A single test elsewhere may carry @pytest.mark.database.
DATABASE_MODULES = frozenset({
    "test_db", "test_db_pool", "test_migrations", "test_step_rows_ways_in", "test_orphan_personal_projects", "test_backups", "test_backup_files", "test_manage", "test_dbchoice",
    "test_dbmove", "test_database_move_progress", "test_settings_database", "test_maintenance", "test_instance_watch",
    "test_insights", "test_insights_rollups", "test_text_keys", "test_overview_pages", "test_run_queue",
    "test_run_records", "test_scheduler", "test_trash", "test_vanished_rows", "test_saving", "test_custom_step_drafts",
    "test_webhooks", "test_login_throttle", "test_sql_steps", "test_api_log", "test_look_choices",
    "test_workflow_drafts",  # look_choices, drafts: audit targets as text, the savepoint (7. 12.)
    "test_authors",  # plan 82: the kept roles, the foreign keys of a deleted account, needing and running_of
    "test_jira_hooks"})  # rows of webhooks kept until Jira removed them, JSON problems (plan 70)


def pytest_collection_modifyitems(config, items):
    for item in items:
        if item.module.__name__.rsplit(".", 1)[-1] in DATABASE_MODULES:
            item.add_marker(pytest.mark.database)


def _pg_url(name: str) -> str:
    return f"postgresql+psycopg://{_pg_user()}@{_pg_host()}:5432/{name}"


def _pg_empty_schema(name: str) -> None:
    import psycopg

    with psycopg.connect(_pg_dsn(name), autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("CREATE SCHEMA public")


def _pg_shape(conn) -> tuple:
    """What a test may change of the schema itself: its revision, and each table with its columns."""
    revision = conn.execute("SELECT version_num FROM alembic_version").fetchall() \
        if conn.execute("SELECT to_regclass('public.alembic_version')").fetchone()[0] else []
    columns = conn.execute("SELECT c.relname, a.attname, a.atttypid FROM pg_class c "
                           "JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_attribute a ON a.attrelid = c.oid "
                           "WHERE n.nspname = 'public' AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped "
                           "ORDER BY 1, 2").fetchall()
    return tuple(revision), tuple(columns)


# The owner, 7. 12. (the suite took two hours): every test migrated an empty database (49 migrations, 8 000 times).
# Now the schema is migrated once a run; a test gets its own copy of it with no rows: on SQLite a copy of the migrated
# file, on PostgreSQL the run's database emptied (TRUNCATE; the migrations add no rows to an empty database). A test
# that changed the schema itself (a downgrade, a restore) is noticed by the shape, and the schema is built again. A
# test of the migrations themselves asks for an empty database (@pytest.mark.empty_database).
@pytest.fixture(scope="session")
def _migrated(_postgres_database, tmp_path_factory):
    """The migrated template: (the SQLite file, None) or (None, the shape of the PostgreSQL schema)."""
    from flowyard.dbmigrate import upgrade_to_head

    if _postgres_database is None:
        template = tmp_path_factory.mktemp("migrated") / "flowyard-template.db"
        upgrade_to_head(f"sqlite:///{template}")
        return template, None
    import psycopg

    _pg_empty_schema(_postgres_database)
    upgrade_to_head(_pg_url(_postgres_database))
    with psycopg.connect(_pg_dsn(_postgres_database), autocommit=True) as conn:
        return None, _pg_shape(conn)


@pytest.fixture
def database_url(request, _postgres_database, _migrated, tmp_path) -> str:
    """URL of a database for this test: migrated with no rows, or empty with @pytest.mark.empty_database."""
    empty = request.node.get_closest_marker("empty_database") is not None
    if _postgres_database is None:
        path = tmp_path / "flowyard-test.db"
        if not empty:
            import shutil

            shutil.copyfile(_migrated[0], path)
        return f"sqlite:///{path}"
    import psycopg

    from flowyard.dbmigrate import upgrade_to_head

    if empty:
        _pg_empty_schema(_postgres_database)
        return _pg_url(_postgres_database)
    with psycopg.connect(_pg_dsn(_postgres_database), autocommit=True) as conn:
        same = _pg_shape(conn) == _migrated[1]
        if same:
            tables = [row[0] for row in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'")]
            if tables:
                conn.execute("TRUNCATE " + ", ".join(f'"{table}"' for table in tables) + " RESTART IDENTITY CASCADE")
    if not same:  # a test before changed the schema itself: built again
        _pg_empty_schema(_postgres_database)
        upgrade_to_head(_pg_url(_postgres_database))
    return _pg_url(_postgres_database)


@pytest.fixture
def database(database_url):
    """A migrated, empty database for this test."""
    from flowyard.db import Database
    from flowyard.dbmigrate import upgrade_to_head

    upgrade_to_head(database_url)
    db = Database(database_url)
    yield db
    db.dispose()


OWNER_EMAIL = "owner@example.com"
OWNER_PASSWORD = "owner-password-1"


@pytest.fixture
def settings(tmp_path, database_url):
    """Settings of a test instance: its own data directory, the test database."""
    # The test client calls itself "testserver" - a DNS name, which the first-owner setup
    # accepts only when it is listed.
    import dataclasses

    from flowyard.config import load_settings

    # No worker threads (design of runs, B5): a run a test queues stays queued, unless the test
    # starts workers itself (make_client(workers=1), or runs.workers.Workers).
    return dataclasses.replace(load_settings({"FLOWYARD_DATA_DIR": str(tmp_path / "data"),
                                              "FLOWYARD_DATABASE_URL": database_url, "FLOWYARD_AUTO_MIGRATE": "1",
                                              "FLOWYARD_ALLOWED_HOSTS": "testserver"}), workers=0)


@pytest.fixture
def make_client(settings):
    """Factory for test clients. Keyword arguments change the settings (dataclasses.replace);
    `address` is the client's IP address as the app sees it."""
    import dataclasses

    from fastapi.testclient import TestClient

    from flowyard.web import create_app

    opened = []

    def make(*, address: str = "testclient", base_url: str = "http://testserver", **changes):
        app = create_app(dataclasses.replace(settings, **changes) if changes else settings)
        client = TestClient(app, base_url=base_url, client=(address, 50000), follow_redirects=False)
        client.__enter__()
        opened.append(client)
        return client

    yield make
    for client in opened:
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client):
    return make_client()


@pytest.fixture
def owner(client):
    """The instance's first owner (created directly, not through the setup page)."""
    from flowyard import accounts

    with client.app.state.database.session() as session:
        user = accounts.create_first_admin(session, email=OWNER_EMAIL, name="Olivia", password=OWNER_PASSWORD,
                                           language=None)
    return user, OWNER_PASSWORD


def sign_in_cookie(client, user_id: int) -> None:
    """Give the client a session for a user without the login page (for shell tests)."""
    from datetime import timedelta

    from flowyard import web_sessions
    from flowyard.models import User

    with client.app.state.database.session() as session:
        token = web_sessions.create_session(session, session.get(User, user_id), max_age=timedelta(hours=1),
                                            ip=None, user_agent=None)
    # over https the cookie is the host's only (web/base.py cookie_name)
    secure = str(client.base_url).startswith("https")
    client.cookies.set("__Host-flowyard_session" if secure else "flowyard_session", token)


def form_token(client, path: str) -> str:
    """The csrf_token of the form on a page."""
    import re

    match = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert match, f"no CSRF token on {path}"
    return match.group(1)


def login(client, email: str, password: str, next_path: str | None = None):
    """Sign in through the login form; returns the POST response."""
    data = {"csrf_token": form_token(client, "/login"), "email": email, "password": password}
    if next_path is not None:
        data["next"] = next_path
    return client.post("/login", data=data)


@contextmanager
def write_lock(database, table: str, row_id) -> Iterator[None]:
    """Block writes to a row from a second connection until the block ends (also on failure).

    SQLite: a raw sqlite3 connection holds BEGIN IMMEDIATE, the write lock of the whole
    database; reads still go on (WAL). PostgreSQL: a second connection holds
    SELECT ... FOR UPDATE on the row in an open transaction; plain reads of the row go on."""
    if database.backend == "sqlite":
        import sqlite3

        raw = sqlite3.connect(database.engine.url.database, timeout=0, isolation_level=None)
        try:
            raw.execute("BEGIN IMMEDIATE")
            yield
        finally:
            raw.close()  # closing ends the open transaction and frees the lock
        return
    from sqlalchemy import text

    connection = database.engine.connect()
    try:
        connection.execute(text(f"SELECT 1 FROM {table} WHERE id = :id FOR UPDATE"), {"id": row_id})
        yield
    finally:
        connection.rollback()
        connection.close()
