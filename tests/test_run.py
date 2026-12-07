# SPDX-License-Identifier: AGPL-3.0-or-later
"""run.py: start the server and say how it runs, or show why it cannot."""
import dataclasses
import socket
import threading
import time
import urllib.error
import urllib.request
from typing import NamedTuple

import pytest
from fastapi import FastAPI

import run
from flowyard import __version__, accounts, outage
from flowyard.config import redact_url
from flowyard.db import DatabaseUnavailable, describe_database_error
from flowyard.dbmigrate import current_revision, head_revision
from flowyard.models import User
from flowyard.web import create_app


@pytest.fixture
def env(monkeypatch, tmp_path, database_url):
    monkeypatch.setenv("FLOWYARD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FLOWYARD_DATABASE_URL", database_url)
    # Keys and settings from the developer's shell must not leak in: a set FLOWYARD_ENCRYPTION_KEY
    # would survive the "lost" data directory of the key tests.
    for name in ("FLOWYARD_SECRET_KEY", "FLOWYARD_ENCRYPTION_KEY", "FLOWYARD_AUTO_MIGRATE"):
        monkeypatch.delenv(name, raising=False)
    return database_url


class Outage(NamedTuple):
    host: str
    port: int
    problem: outage.Problem
    retry: object


@pytest.fixture
def outages(monkeypatch):
    """run.serve_outage, recorded. It returns at once, as when the database answered; a test
    that would show the page over and over gets a KeyboardInterrupt (Ctrl-C) instead."""
    calls = []

    def serve_outage(host, port, problem, retry, adjust=None):
        calls.append(Outage(host, port, problem, retry))
        if len(calls) > 5:
            raise KeyboardInterrupt

    monkeypatch.setattr(run, "serve_outage", serve_outage)
    return calls


@pytest.fixture
def started(monkeypatch, outages):
    calls = []
    monkeypatch.setattr(run, "_serve", lambda app, **kwargs: bool(calls.append((app, kwargs))))  # never back
    return calls


def test_run_arguments_parsed(env, started):
    assert run.main(["--host", "0.0.0.0", "--port", "9100"]) == 0
    app, kwargs = started[0]
    assert isinstance(app, FastAPI)
    assert (kwargs["host"], kwargs["port"], kwargs["proxy_headers"]) == ("0.0.0.0", 9100, False)


def test_run_migrates_before_start(env, started):
    run.main([])
    assert current_revision(env) == head_revision()


REVISION = "The database is not at the revision this Flowyard needs."


def test_run_config_error_exit_code(env, started, outages, monkeypatch, capsys):
    monkeypatch.setenv("FLOWYARD_PORT", "not-a-number")
    assert run.main([]) == 1
    assert "FLOWYARD_PORT" in capsys.readouterr().err
    assert started == []
    # The port cannot be read: the page runs on the default one.
    assert [(o.host, o.port, o.retry) for o in outages] == [("127.0.0.1", 8460, None)]
    assert "FLOWYARD_PORT" in outages[0].problem.advice("en")


def test_config_error_shows_the_page_on_the_configured_port(env, started, outages, monkeypatch, capsys):
    monkeypatch.setenv("FLOWYARD_PUBLIC_URL", "ftp://flowyard.example.com")
    monkeypatch.setenv("FLOWYARD_HOST", "0.0.0.0")
    monkeypatch.setenv("FLOWYARD_PORT", "9123")
    assert run.main([]) == 1
    assert "FLOWYARD_PUBLIC_URL" in capsys.readouterr().err
    assert [(o.host, o.port, o.retry) for o in outages] == [("0.0.0.0", 9123, None)]
    assert outages[0].problem.key == "Flowyard cannot start with this configuration."
    assert run.main(["--host", "127.0.0.2", "--port", "9200"]) == 1
    assert (outages[1].host, outages[1].port) == ("127.0.0.2", 9200)
    assert started == []


@pytest.mark.empty_database  # it starts from a database with no schema
def test_run_refuses_unmigrated_database_without_auto_migrate(env, started, outages, monkeypatch, capsys):
    monkeypatch.setenv("FLOWYARD_AUTO_MIGRATE", "0")
    assert run.main(["--port", "9300"]) == 1
    assert "manage.py migrate" in capsys.readouterr().err
    assert started == []
    assert [(o.port, o.retry, o.problem.key) for o in outages] == [(9300, None, REVISION)]
    assert "manage.py migrate" in outages[0].problem.advice("en")


def test_run_refuses_newer_database_without_auto_migrate(env, started, outages, monkeypatch, capsys):
    from sqlalchemy import text

    from flowyard.db import make_engine
    from flowyard.dbmigrate import upgrade_to_head

    upgrade_to_head(env)
    engine = make_engine(env)
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'ffffffffffff'"))
    engine.dispose()
    monkeypatch.setenv("FLOWYARD_AUTO_MIGRATE", "0")
    assert run.main([]) == 1
    assert "newer" in capsys.readouterr().err
    assert started == []
    assert [(o.retry, o.problem.key) for o in outages] == [(None, REVISION)]


def test_run_starts_on_current_database_without_auto_migrate(env, started, monkeypatch):
    from flowyard.dbmigrate import upgrade_to_head

    upgrade_to_head(env)
    monkeypatch.setenv("FLOWYARD_AUTO_MIGRATE", "0")
    assert run.main([]) == 0 and len(started) == 1


def test_run_unreachable_database_is_one_line(env, started, outages, monkeypatch, capsys):
    """The page waits for the database; Ctrl-C there (uvicorn raises it again once the page has
    stopped) ends Flowyard with 1."""
    def interrupted(host, port, problem, retry, adjust=None):
        outages.append(Outage(host, port, problem, retry))
        raise KeyboardInterrupt

    monkeypatch.setattr(run, "serve_outage", interrupted)
    monkeypatch.setenv("FLOWYARD_DATABASE_URL", "postgresql://nobody@127.0.0.1:1/nothing")
    assert run.main([]) == 1
    err = capsys.readouterr().err
    assert "Traceback" not in err and "refused" in err.lower()
    assert "127.0.0.1:1" in err and len(err.strip().splitlines()) == 1
    assert len(outages) == 1 and outages[0].problem.retryable and outages[0].retry is not None
    assert started == []


def test_database_that_comes_up_later_is_used_without_restart(env, started, outages, monkeypatch, capsys):
    attempts = []

    def create_app_once_the_database_is_up(settings):
        attempts.append(settings)
        if len(attempts) < 3:
            raise DatabaseUnavailable("PostgreSQL at {host}:{port} does not accept the connection yet: {reason}",
                                      {"host": "db", "port": 5432, "reason": "Connection refused"}, retryable=True)
        return create_app(settings)

    monkeypatch.setattr(run, "create_app", create_app_once_the_database_is_up)
    assert run.main(["--port", "9400"]) == 0
    assert len(attempts) == 3 and len(started) == 1
    assert [(o.port, o.problem.retryable) for o in outages] == [(9400, True), (9400, True)]
    assert all(o.retry is not None for o in outages)
    assert outages[0].retry() is None  # it asks the configured database, which answers
    err = capsys.readouterr().err
    assert err.count("PostgreSQL at db:5432 does not accept the connection yet") == 2  # every failure is printed


def test_retry_says_why_the_database_does_not_answer(env, started, outages, monkeypatch):
    """The retry asks the configured database; while it does not answer, it says why now."""
    monkeypatch.setenv("FLOWYARD_DATABASE_URL", "postgresql://nobody@127.0.0.1:1/nothing")
    assert run.main([]) == 1  # the fixture stops the sixth page with Ctrl-C
    why = outages[0].retry()
    assert isinstance(why, DatabaseUnavailable) and why.retryable and "Connection refused" in str(why)


def _transient_error(database_url: str):
    """What the driver raises when the database is away for a moment: SQLite locked by another
    program past the busy timeout, PostgreSQL shutting down."""
    from sqlalchemy.exc import OperationalError

    if database_url.startswith("sqlite"):
        import sqlite3

        return OperationalError("CREATE TABLE users", None, sqlite3.OperationalError("database is locked"))
    import psycopg

    return OperationalError("CREATE TABLE users", None,
                            psycopg.errors.AdminShutdown("terminating connection due to administrator command"))


@pytest.mark.empty_database  # it starts from a database with no schema
def test_a_migration_cut_off_by_the_database_is_tried_again(env, started, outages, monkeypatch, capsys):
    """The steps of one run share one transaction, so the cut-off run leaves the revision it
    started from and starting again begins there: the page waits for the database instead of a
    manual restart."""
    from flowyard import dbmigrate

    real_check, steps = dbmigrate.check_foreign_keys, []

    def cut_off_once(connection, revision):  # runs after every step, inside the run's transaction
        steps.append(revision)
        if len(steps) == 1:
            raise _transient_error(env)
        real_check(connection, revision)

    monkeypatch.setattr(dbmigrate, "check_foreign_keys", cut_off_once)
    assert run.main([]) == 0
    assert [(o.problem.retryable, o.retry is not None) for o in outages] == [(True, True)]
    assert len(started) == 1 and current_revision(env) == head_revision()
    assert steps[0] == steps[1]  # the step that was cut off ran again
    err = capsys.readouterr().err
    assert ("database is locked" if env.startswith("sqlite") else "terminating connection") in err


def _store_a_secret(database_url, data_dir) -> None:
    """Store a secret setting with the instance's current encryption key (from its key file)."""
    from flowyard import instance_settings
    from flowyard.db import Database
    from flowyard.secret_box import SecretBox

    key = (data_dir / "encryption_key").read_text(encoding="utf-8").strip()
    database = Database(database_url)
    with database.session() as session:
        instance_settings.set_secret(session, "smtp_password", "hunter2-long", SecretBox([key]))
    database.dispose()


def _recorded_key_id(database_url) -> str | None:
    from flowyard import instance_settings
    from flowyard.db import Database

    database = Database(database_url)
    with database.session() as session:
        recorded = instance_settings.get(session, instance_settings.ENCRYPTION_KEY_ID_KEY)
    database.dispose()
    return recorded


def _record_migrations(monkeypatch) -> list[str]:
    """The revisions Alembic is asked to upgrade to (the upgrades still run)."""
    from flowyard import dbmigrate

    calls, real_upgrade = [], dbmigrate.command.upgrade

    def upgrade(config, revision, *args, **kwargs):
        calls.append(revision)
        return real_upgrade(config, revision, *args, **kwargs)

    monkeypatch.setattr(dbmigrate.command, "upgrade", upgrade)
    return calls


@pytest.mark.empty_database  # it starts from a database with no schema
def test_run_first_start_on_an_empty_database_migrates_then_records_the_key(env, started, tmp_path, monkeypatch):
    from flowyard.secret_box import SecretBox

    migrations = _record_migrations(monkeypatch)
    assert run.main([]) == 0
    assert migrations == ["head"] and current_revision(env) == head_revision()
    key = (tmp_path / "data" / "encryption_key").read_text(encoding="utf-8").strip()
    assert _recorded_key_id(env) == SecretBox.key_id(key)


def test_run_checks_the_encryption_key_before_migrating(env, started, outages, tmp_path, monkeypatch, capsys):
    """A start with the wrong key leaves an existing database as it was: going back needs no downgrade."""
    import shutil

    assert run.main([]) == 0
    _store_a_secret(env, tmp_path / "data")
    shutil.rmtree(tmp_path / "data")
    migrations = _record_migrations(monkeypatch)
    assert run.main([]) == 1
    assert "forget-encryption-key" in capsys.readouterr().err
    assert migrations == []


def test_wrong_encryption_key_shows_the_page_and_exits_1(env, started, outages, tmp_path, capsys):
    import shutil

    assert run.main([]) == 0
    _store_a_secret(env, tmp_path / "data")
    shutil.rmtree(tmp_path / "data")  # the database lives elsewhere (PostgreSQL, another volume)
    assert run.main([]) == 1
    err = capsys.readouterr().err
    assert "FLOWYARD_ENCRYPTION_KEY" in err and "encryption_key" in err
    assert "forget-encryption-key --discard-secrets" in err
    assert "Traceback" not in err and len(err.strip().splitlines()) == 1
    assert len(started) == 1
    assert [(o.host, o.port, o.retry) for o in outages] == [("127.0.0.1", 8460, None)]
    problem = outages[0].problem
    assert problem.key == "The encryption key is not the one the stored secrets were written with."
    assert "forget-encryption-key --discard-secrets" in problem.advice("cs")  # the English message


def test_run_adopts_a_new_encryption_key_when_nothing_is_encrypted(env, started, tmp_path, caplog):
    import logging
    import shutil

    from flowyard.secret_box import SecretBox

    assert run.main([]) == 0
    shutil.rmtree(tmp_path / "data")  # lost before anything was encrypted
    with caplog.at_level(logging.WARNING):
        assert run.main([]) == 0
    assert len(started) == 2
    new_key = (tmp_path / "data" / "encryption_key").read_text(encoding="utf-8").strip()
    assert _recorded_key_id(env) == SecretBox.key_id(new_key)
    assert [r.levelno for r in caplog.records if r.name == "flowyard.instance_settings"] == [logging.WARNING]


def test_run_starts_again_with_the_same_encryption_key(env, started):
    assert run.main([]) == 0
    assert run.main([]) == 0
    assert len(started) == 2


@pytest.fixture
def app(settings):
    app = create_app(settings)
    yield app
    app.state.database.dispose()


def _summary(settings, app) -> tuple[str, dict[str, str]]:
    """The first start-up line, and the others as {label: value}."""
    first, *rest = run.startup_lines(settings, app)
    return first, {label.strip(): value.strip() for label, value in (line.split(":", 1) for line in rest)}


@pytest.mark.empty_database  # it starts from a database with no schema
def test_run_prints_the_startup_summary(env, started, capsys):
    assert run.main([]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"Flowyard {__version__} starts at http://127.0.0.1:8460\n")
    assert "/setup" in out and f"created at revision {head_revision()}" in out


@pytest.mark.empty_database  # it starts from a database with no schema
def test_startup_lines_without_owner_point_to_setup(settings, app):
    first, summary = _summary(settings, app)
    address = f"http://{settings.host}:{settings.port}"
    assert first == f"Flowyard {__version__} starts at {address}"
    assert summary["Database"] == redact_url(settings.database_url)
    assert summary["Schema"] == f"created at revision {head_revision()}"
    assert summary["Accounts"] == f"none yet – open {address}/setup or run: python manage.py create-owner"


@pytest.mark.parametrize(("host", "public_origin", "setup"), [
    ("0.0.0.0", None, "http://127.0.0.1:8460/setup"),
    ("::", None, "http://127.0.0.1:8460/setup"),
    ("192.168.1.5", None, "http://192.168.1.5:8460/setup"),
    ("::1", None, "http://[::1]:8460/setup"),
    ("0.0.0.0", "https://flowyard.example.com", "https://flowyard.example.com/setup"),
], ids=["every-ipv4-address", "every-address", "one-address", "ipv6-address", "public-address"])
def test_setup_hint_gives_an_address_a_browser_opens(settings, app, host, public_origin, setup):
    """Browsers refuse http://0.0.0.0 (Docker sets FLOWYARD_HOST=0.0.0.0); people use the
    public address when there is one."""
    _, summary = _summary(dataclasses.replace(settings, host=host, port=8460, public_origin=public_origin), app)
    assert summary["Accounts"] == f"none yet – open {setup} or run: python manage.py create-owner"


def test_startup_lines_count_accounts_and_report_the_schema(settings, app):
    with app.state.database.session() as session:
        accounts.create_first_admin(session, email="owner@example.com", name="Olivia", password="owner-password-1",
                                    language=None)
    again = create_app(settings)
    try:
        _, summary = _summary(settings, again)
        assert (summary["Accounts"], summary["Schema"]) == ("1 account", f"up to date at {head_revision()}")
        with again.state.database.session() as session:
            session.add(User(email="bob@example.com", name="Bob"))
        again.state.migration = ("0000", head_revision())
        _, summary = _summary(settings, again)
        assert (summary["Accounts"], summary["Schema"]) == ("2 accounts", f"upgraded from 0000 to {head_revision()}")
    finally:
        again.state.database.dispose()


def test_startup_lines_name_proxy_cookies_and_data_dir(settings, app):
    _, summary = _summary(settings, app)
    assert (summary["Public address"], summary["Trusted proxies"], summary["Cookies"]) == (
        "not set", "none", "Secure over https")
    assert summary["Data directory"] == str(settings.data_dir)
    behind_proxy = dataclasses.replace(settings, public_origin="https://flowyard.example.com",
                                       trusted_proxies=("10.0.0.0/8", "192.168.1.1"), cookie_secure=True)
    _, summary = _summary(behind_proxy, app)
    assert (summary["Public address"], summary["Trusted proxies"], summary["Cookies"]) == (
        "https://flowyard.example.com", "10.0.0.0/8, 192.168.1.1", "Secure always")
    _, summary = _summary(dataclasses.replace(settings, cookie_secure=False), app)
    assert summary["Cookies"] == "never Secure"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_serve_outage_shows_the_page_until_the_database_answers(monkeypatch):
    """A real server (in a thread: uvicorn then leaves the signals alone). retry runs in a thread
    of its own every RETRY_SECONDS; once it says the database answers (None), the server stops
    and serve_outage returns."""
    monkeypatch.setattr(run, "RETRY_SECONDS", 0.05)
    port, answers = _free_port(), []
    problem = outage.Problem("Flowyard cannot start with this configuration.")

    def retry() -> DatabaseUnavailable | None:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2)
        except urllib.error.HTTPError as error:
            answers.append(error.code)
        except urllib.error.URLError:
            answers.append("not listening yet")
        return None if answers.count(503) == 2 else DatabaseUnavailable("Flowyard cannot start with this configuration.")

    server = threading.Thread(target=run.serve_outage, args=("127.0.0.1", port, problem, retry), daemon=True)
    server.start()
    server.join(timeout=10)
    assert not server.is_alive(), "serve_outage did not return after retry said the database answers"
    assert answers.count(503) == 2 and answers[-1] == 503


def _outage_text(port: int) -> str | None:
    """The text of the page; None while the server does not listen yet."""
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)
    except urllib.error.HTTPError as error:
        return error.read().decode("utf-8")
    except urllib.error.URLError:
        return None
    raise AssertionError("the page answered without an error")


def _connect_error(message: str):
    import psycopg
    from sqlalchemy.exc import OperationalError

    return OperationalError(None, None, psycopg.OperationalError(message))


def test_the_page_and_the_console_follow_the_current_reason(monkeypatch, capsys):
    """PostgreSQL started later answers, but refuses the password: the page shows the reason of
    the last try, not the first one, and the console prints every new reason once. Whatever the
    reason, Flowyard goes on asking, and the page says so."""
    import psycopg
    from sqlalchemy.exc import ProgrammingError

    monkeypatch.setattr(run, "RETRY_SECONDS", 0.05)
    url = "postgresql://flowyard:pw-secret@db.example.com:5432/flowyard"
    server_at = 'connection failed: connection to server at "db.example.com" (10.0.0.5), port 5432 failed: '
    refused = describe_database_error(url, _connect_error(server_at + "Connection refused"))
    wrong_password = describe_database_error(
        url, _connect_error(server_at + 'FATAL:  password authentication failed for user "flowyard"'))
    other = describe_database_error(url, ProgrammingError("SELECT 1", None, psycopg.errors.UndefinedTable(
        'relation "x" does not exist')))
    assert not other.retryable
    answers, pages, port = [refused, wrong_password, wrong_password, other], [], _free_port()

    def retry():
        text = _outage_text(port)
        if text is None:
            return refused  # not listening yet: the reason the page starts with
        pages.append(text)
        return answers.pop(0) if answers else None

    server = threading.Thread(target=run.serve_outage, args=("127.0.0.1", port, outage.problem_for(refused), retry),
                              daemon=True)
    server.start()
    server.join(timeout=15)
    assert not server.is_alive(), "serve_outage did not return after retry said the database answers"
    assert len(pages) == 5
    assert all("Connection refused" in text for text in pages[:2])
    assert all("password authentication failed" in text for text in pages[2:4])
    assert "Cannot use the database: relation" in pages[4] and "starts by itself once the database answers" in pages[4]
    err = capsys.readouterr().err
    assert "Connection refused" not in err  # the page started with it: run._explain printed it
    assert err.count("password authentication failed") == 1 and err.count('relation "x" does not exist') == 1


def test_a_real_start_with_a_config_error_serves_the_page_until_it_is_stopped(tmp_path):
    """run.py in a process of its own, its output a pipe (as under Docker): the page answers 503
    on the configured port, SIGTERM stops it, and the console lines are not lost in a buffer."""
    import os
    import signal
    import subprocess
    import sys
    import time
    from pathlib import Path

    port = _free_port()
    env = {name: value for name, value in os.environ.items() if not name.startswith("FLOWYARD_")}
    env.update(FLOWYARD_DATA_DIR=str(tmp_path / "data"), FLOWYARD_PORT=str(port),
               FLOWYARD_PUBLIC_URL="ftp://flowyard.example.com")
    process = subprocess.Popen([sys.executable, "run.py"], cwd=Path(run.__file__).parent, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        status, deadline = None, time.monotonic() + 15
        while status is None and time.monotonic() < deadline and process.poll() is None:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
            except urllib.error.HTTPError as error:
                status = error.code
            except urllib.error.URLError:
                time.sleep(0.1)
        assert status == 503
        process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=15)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode == -signal.SIGTERM  # uvicorn stops, then raises the signal again
    assert f"A page explaining why Flowyard cannot start runs at http://127.0.0.1:{port}" in out
    assert "FLOWYARD_PUBLIC_URL" in err and "Traceback" not in err


def test_the_log_file_starts_before_the_database_is_asked(env, started, outages, monkeypatch, tmp_path):
    """A database that does not answer is said in the log file too, not only on the console."""
    from flowyard import applog

    monkeypatch.setenv("FLOWYARD_DATABASE_URL", "postgresql+psycopg://nobody@127.0.0.1:1/none")
    try:
        assert run.main([]) == 1
        log = (tmp_path / "data" / "logs" / "flowyard.log").read_text(encoding="utf-8")
        assert "Flowyard cannot start" in log
    finally:
        applog.shutdown()


def test_a_try_that_breaks_keeps_the_page_and_the_retries(caplog):
    """Left from the 01b review: an exception while describing the error stopped the retries,
    although the page went on saying it tries again."""
    from types import SimpleNamespace

    shown = run.outage.Problem("x", {}, None, {}, True)
    app = SimpleNamespace(state=SimpleNamespace(problem=shown))
    server = SimpleNamespace(should_exit=False)

    def breaks():
        raise RuntimeError("describing failed")

    with caplog.at_level("ERROR"):
        assert run._ask_once(app, breaks, server) is False
    assert app.state.problem is shown and not server.should_exit
    assert any("describing failed" in record.getMessage() or record.exc_info for record in caplog.records)
    assert run._ask_once(app, lambda: None, server) is True and server.should_exit


def test_a_reason_that_breaks_when_printed_keeps_the_retries_and_a_lasting_fault_logs_one_traceback(caplog):
    """Review of plan 11 (M6): printing the reason sat outside the guard, and a fault that lasts
    wrote a whole traceback every RETRY_SECONDS; now one traceback per kind of fault, then a line."""
    from types import SimpleNamespace

    class Unprintable(run.DatabaseUnavailable):
        def __str__(self):
            raise RuntimeError("unprintable")

    app = SimpleNamespace(state=SimpleNamespace(problem=None))
    server = SimpleNamespace(should_exit=False)
    why = Unprintable("x")
    with caplog.at_level("ERROR"):
        for _ in range(3):
            assert run._ask_once(app, lambda: why, server) is False
    assert not server.should_exit
    assert [bool(record.exc_info) for record in caplog.records] == [True, False, False]


# --- the database chosen at the first start (plan 27, Task 3) ---------------------------------------------

def test_nothing_chosen_serves_the_choice_then_starts(monkeypatch, tmp_path, started):
    import re

    from starlette.testclient import TestClient

    from flowyard import dbchoice

    monkeypatch.setenv("FLOWYARD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("FLOWYARD_DATABASE_URL", raising=False)
    served = []

    class Choosing:
        """uvicorn's server, standing for the admin: the page answered, SQLite chosen and saved."""

        def __init__(self, config):
            self.app, self.should_exit = config.app, False
            served.append(self)

        def run(self):
            client = TestClient(self.app, base_url="http://127.0.0.1:8460")
            token = re.search(r'name="token" value="([^"]+)"', client.get("/").text).group(1)
            assert "Choose the database" in client.get("/setup").text
            client.post("/choose-database", data={"token": token, "kind": "sqlite", "action": "save"})
            assert "reload this page" in client.get("/workflows").text  # the address answers while it gets ready
            for _ in range(300):  # the database made ready beside the page, then the page stops (review M12)
                if self.should_exit:
                    break
                time.sleep(0.05)
            assert self.should_exit

    monkeypatch.setattr(run.uvicorn, "Server", Choosing)
    assert run.main([]) == 0
    assert len(served) == 1 and dbchoice.load(tmp_path / "data") == {"kind": "sqlite"}
    app, _kwargs = started[0]
    assert isinstance(app, FastAPI) and app.state.settings.database_url == f"sqlite:///{tmp_path / 'data' / 'flowyard.db'}"


def test_a_chosen_database_never_shows_the_choice(env, started, monkeypatch):
    def never(_settings):
        raise AssertionError("the choice was shown")

    monkeypatch.setattr(run, "serve_choice", never)
    assert run.main([]) == 0 and started


def test_a_chosen_postgresql_that_does_not_answer_says_its_choice(monkeypatch, tmp_path, outages):
    """Review M14: the outage page of a database chosen on the page names database.json, not the variable."""
    from flowyard import dbchoice

    monkeypatch.setenv("FLOWYARD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("FLOWYARD_DATABASE_URL", raising=False)
    dbchoice.save(tmp_path / "data", {"kind": "postgresql", "host": "127.0.0.1", "port": 1, "database": "fy",
                                      "user": "fy", "password": "pw"})
    assert run.main([]) == 1
    assert outages[0].problem.advice_key == dbchoice.CHECK_THE_CHOICE
    assert outages[0].problem.advice_values == {"file": str(tmp_path / "data" / "database.json")}


def test_a_postgresql_chosen_on_the_page_starts(monkeypatch, tmp_path, started):
    """Review M18: Flowyard starts on a PostgreSQL saved through the page (the test server, a database of its own)."""
    import os
    import re
    import secrets

    import sqlalchemy
    from starlette.testclient import TestClient

    if not os.environ.get("PGPASSFILE"):
        pytest.skip("no PostgreSQL test server")
    from tests.conftest import _pg_host, _pg_user, pg_admin_url, pg_password

    password = pg_password()
    name = f"flowyard_test_choice_{secrets.token_hex(4)}"
    admin = sqlalchemy.create_engine(pg_admin_url(), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(sqlalchemy.text(f"CREATE DATABASE {name}"))
    monkeypatch.setenv("FLOWYARD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("FLOWYARD_DATABASE_URL", raising=False)

    class Choosing:
        def __init__(self, config):
            self.app, self.should_exit = config.app, False

        def run(self):
            client = TestClient(self.app, base_url="http://127.0.0.1:8460")
            token = re.search(r'name="token" value="([^"]+)"', client.get("/").text).group(1)
            client.post("/choose-database", data={"token": token, "kind": "postgresql", "host": _pg_host(),
                                                  "port": "5432", "database": name, "user": _pg_user(),
                                                  "password": password, "action": "save"})
            for _ in range(600):
                if self.should_exit:
                    break
                time.sleep(0.05)

    monkeypatch.setattr(run.uvicorn, "Server", Choosing)
    try:
        assert run.main([]) == 0
        app, _kwargs = started[0]
        assert sqlalchemy.make_url(app.state.settings.database_url).database == name
        app.state.database.dispose()
    finally:
        with admin.connect() as conn:
            conn.execute(sqlalchemy.text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        admin.dispose()


def test_the_first_account_page_goes_back_to_the_choice(monkeypatch, tmp_path):
    """The owner, 30. 11.: Choose another database on the first account's page stops the app, forgets the choice and
    the SQLite file it made (no account in it), and asks again, in the same process."""
    import re

    from starlette.testclient import TestClient

    from flowyard import dbchoice

    data = tmp_path / "data"
    monkeypatch.setenv("FLOWYARD_DATA_DIR", str(data))
    monkeypatch.delenv("FLOWYARD_DATABASE_URL", raising=False)
    choices, served = [], []

    class Choosing:
        def __init__(self, config):
            self.app, self.should_exit = config.app, False

        def run(self):
            client = TestClient(self.app, base_url="http://127.0.0.1:8460")
            token = re.search(r'name="token" value="([^"]+)"', client.get("/").text).group(1)
            choices.append("asked")
            client.post("/choose-database", data={"token": token, "kind": "sqlite", "action": "save"})
            for _ in range(300):
                if self.should_exit:
                    break
                time.sleep(0.05)

    def serve(app, **_kwargs):
        served.append(app)
        if len(served) == 1:  # the admin presses Choose another database
            assert (data / "flowyard.db").exists() and app.state.settings.database_from == "choice"
            return True
        return False

    monkeypatch.setattr(run.uvicorn, "Server", Choosing)
    monkeypatch.setattr(run, "_serve", serve)
    assert run.main([]) == 0
    assert choices == ["asked", "asked"] and len(served) == 2
    assert dbchoice.load(data) == {"kind": "sqlite"}
