# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Flowyard launcher.

This is the file you run:  python run.py [--host HOST] [--port PORT]

It loads the configuration (environment variables, see flowyard/config.py), brings the
database to the newest schema, prints how the instance is set up (startup_lines) and hands
the application to uvicorn, the web server.

When Flowyard cannot start it does not exit: it prints why and serves a page that explains it
on its address (flowyard/outage.py), so a container with a restart policy does not loop and
the browser shows the reason. A database that may come up by itself (PostgreSQL started later
than Flowyard or restarting, SQLite locked by another program) is asked again every
RETRY_SECONDS; the page shows the reason of the last try, and once it answers, Flowyard starts.
"""
from __future__ import annotations

import argparse
import dataclasses
import ipaddress
import logging
import os
import sys
import threading
from collections.abc import Callable
from typing import Any

import uvicorn
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from flowyard import __version__, accounts, applog, dbchoice, dbmigrate, outage
from flowyard.config import (
    DEFAULT_PORT,
    ConfigError,
    Settings,
    load_settings,
    redact_url,
)
from flowyard.db import CHECK_THE_SERVER, DatabaseUnavailable, describe_database_error
from flowyard.dbmigrate import DatabaseTooNew, DatabaseTooOld, ForeignKeyViolation
from flowyard.models import User
from flowyard.web import create_app

log = logging.getLogger("flowyard.run")

COOKIES = {True: "Secure always", None: "Secure over https", False: "never Secure"}
RETRY_SECONDS = 10
# What stops create_app (and startup_lines, which reads the database too) with an explanation;
# anything else is a bug and ends with a traceback.
START_ERRORS = (ConfigError, DatabaseTooNew, DatabaseTooOld, ForeignKeyViolation, DatabaseUnavailable,
                SQLAlchemyError)


def _schema(migration: tuple[str | None, str]) -> str:
    before, after = migration
    if before is None:
        return f"created at revision {after}"
    if before != after:
        return f"upgraded from {before} to {after}"
    return f"up to date at {after}"


def _browser_address(settings: Settings) -> str:
    """Where a browser opens Flowyard: the public address when there is one, otherwise the one
    it listens on - 127.0.0.1 for every address (0.0.0.0 or ::, which browsers refuse)."""
    if settings.public_origin:
        return settings.public_origin
    host = settings.host
    try:
        address = ipaddress.ip_address(host)
    except ValueError:  # a host name
        return f"http://{host}:{settings.port}"
    if address.is_unspecified:
        return f"http://127.0.0.1:{settings.port}"
    return f"http://[{host}]:{settings.port}" if address.version == 6 else f"http://{host}:{settings.port}"


def _accounts(app: FastAPI, settings: Settings) -> str:
    with app.state.database.session() as db:
        if accounts.needs_setup(db):
            return f"none yet – open {_browser_address(settings)}/setup or run: python manage.py create-owner"
        count = db.scalar(select(func.count()).select_from(User)) or 0
    return f"{count} account" if count == 1 else f"{count} accounts"


def startup_lines(settings: Settings, app: FastAPI) -> list[str]:
    """What the console shows when the server starts: where it listens and how it is set up,
    so a wrong setting shows before the first visit. Reads the database (the accounts)."""
    address = f"http://{settings.host}:{settings.port}"
    rows = [("Database", redact_url(settings.database_url)),
            ("Schema", _schema(app.state.migration)),
            ("Accounts", _accounts(app, settings)),
            ("Public address", settings.public_origin or "not set"),
            ("Trusted proxies", ", ".join(settings.trusted_proxies) or "none"),
            ("Cookies", COOKIES[settings.cookie_secure]),
            ("Data directory", str(settings.data_dir))]
    return [f"Flowyard {__version__} starts at {address}",
            *(f"  {label + ':':<17} {value}" for label, value in rows)]


# Why the database does not answer now, or None once it does.
Retry = Callable[[], DatabaseUnavailable | None]


def _on_page(settings: Settings, problem: outage.Problem) -> outage.Problem:
    """A database chosen on the page (database.json) that does not answer: the advice names the choice, not the
    variable (review of plan 27, M14)."""
    if settings.database_from == "choice" and problem.advice_key == CHECK_THE_SERVER:
        return dataclasses.replace(problem, advice_key=dbchoice.CHECK_THE_CHOICE,
                                   advice_values={"file": str(settings.data_dir / dbchoice.FILE)})
    return problem


def _ask_once(app: Any, retry: Retry, server: Any, adjust: Callable[[outage.Problem], outage.Problem] = lambda p: p
              ) -> bool:
    """One try of the retry thread: True once the database answers (the page stops). A reason that
    is not the one shown replaces it and is printed once (stderr). Anything that breaks in the try
    is logged and the last problem stays: the page says it tries again, so it must. A fault that
    lasts logs its traceback once, then a line per try (app.state.fault: the last one)."""
    try:
        why = retry()
        if why is None:
            server.should_exit = True
            return True
        now = dataclasses.replace(adjust(outage.problem_for(why)), retryable=True)
        if now != app.state.problem:
            print(str(why), file=sys.stderr, flush=True)
            app.state.problem = now
        app.state.fault = None
    except Exception as error:  # noqa: BLE001 - the retries go on whatever happened
        fault = f"{type(error).__name__}: {error}"
        if fault == getattr(app.state, "fault", None):
            log.error("Flowyard still cannot ask the database again (%s); it tries again in %s seconds",
                      fault, RETRY_SECONDS)
        else:
            log.exception("Flowyard could not ask the database again; it tries again in %s seconds", RETRY_SECONDS)
        app.state.fault = fault
    return False


def serve_outage(host: str, port: int, problem: outage.Problem, retry: Retry | None,
                 adjust: Callable[[outage.Problem], outage.Problem] = lambda p: p) -> None:
    """Serve the page that explains `problem` until Flowyard is stopped (SIGTERM, or Ctrl-C:
    uvicorn raises the signal again once the page has stopped, so a stop never returns here).

    With `retry`, a thread of its own calls it every RETRY_SECONDS. It says why the database
    does not answer now, or None once it does: then the page stops and this returns. A reason
    that is not the one shown replaces it on the page and is printed once (stderr); whatever
    it is, Flowyard goes on asking, and the page says so."""
    app = outage.outage_app(problem)
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, proxy_headers=False, log_level="warning"))
    # flush: the process may end by a signal, and a pipe (Docker's log) is block-buffered.
    print(f"A page explaining why Flowyard cannot start runs at http://{host}:{port}", flush=True)
    stopped = threading.Event()
    if retry is not None:
        print(f"Flowyard asks the database again every {RETRY_SECONDS} seconds and starts once it answers.",
              flush=True)

        def ask_until_it_answers() -> None:
            while not stopped.wait(RETRY_SECONDS):
                if _ask_once(app, retry, server, adjust):
                    return

        threading.Thread(target=ask_until_it_answers, name="flowyard-retry", daemon=True).start()
    try:
        server.run()
    finally:
        stopped.set()


def serve_choice(settings: Settings) -> dict[str, Any] | None:
    """Serve *Choose the database* (plan 27) on Flowyard's address until the admin saves a choice, and make the
    chosen database ready beside it, so the address answers ("Flowyard starts…") until the app can take it over
    (review M12). {"settings": loaded again, "created": the app and its lines, or None when it could not be made
    (_start then shows why)} or {"error": a ConfigError}; None when Flowyard was stopped first."""
    holder: dict[str, Any] = {}

    def prepare() -> None:
        try:
            again = dataclasses.replace(load_settings(), host=settings.host, port=settings.port)
            holder["settings"] = again
            try:
                holder["created"] = _create(again)
            except START_ERRORS:
                holder["created"] = None
        except ConfigError as error:
            holder["error"] = error
        finally:
            holder["server"].should_exit = True

    def chosen(_choice: dict[str, Any]) -> None:
        threading.Thread(target=prepare, name="flowyard-prepare", daemon=True).start()

    app = dbchoice.choice_app(settings, chosen)
    server = uvicorn.Server(uvicorn.Config(app, host=settings.host, port=settings.port, proxy_headers=False,
                                           log_level="warning"))
    holder["server"] = server
    print(f"No database is chosen yet: choose it at {_browser_address(settings)}", flush=True)
    server.run()
    return holder if ("settings" in holder or "error" in holder) else None


def _outage_address(args: argparse.Namespace) -> tuple[str, int]:
    """Where the page runs when the configuration cannot be loaded: --host and --port, else
    FLOWYARD_HOST and FLOWYARD_PORT as far as they can be read, else 127.0.0.1:8460."""
    host = args.host or os.environ.get("FLOWYARD_HOST", "").strip() or "127.0.0.1"
    if args.port:
        return host, args.port
    try:
        port = int(os.environ.get("FLOWYARD_PORT", "").strip())
    except ValueError:
        port = DEFAULT_PORT
    return host, port if 1 <= port <= 65535 else DEFAULT_PORT


def _explain(settings: Settings, error: BaseException) -> outage.Problem:
    """Print why Flowyard cannot start (one line in English on stderr) and return it for the page."""
    if isinstance(error, SQLAlchemyError):  # startup_lines reads the database too
        error = describe_database_error(settings.database_url, error)
    print(f"Configuration error: {error}" if isinstance(error, ConfigError) else str(error), file=sys.stderr)
    return outage.problem_for(error)


def _create(settings: Settings) -> tuple[FastAPI, list[str]]:
    """The app and its start-up summary. Creating the app checks the encryption key and migrates
    (or checks) the database, in that order (see create_app) - here, before the server starts,
    so a problem shows at once on the console."""
    app = create_app(settings)
    try:
        return app, startup_lines(settings, app)
    except BaseException:
        app.state.database.dispose()
        raise


def _why_no_answer(database_url: str) -> DatabaseUnavailable | None:
    """Why the database does not answer now (None once it does), for the page and the console."""
    error = dbmigrate.connection_error(database_url)
    return None if error is None else describe_database_error(database_url, error)


def _start(settings: Settings) -> tuple[FastAPI, list[str]] | None:
    """Create the app; while it cannot be, show the page on the server's address. A problem
    that may go away by itself (the database does not accept the connection yet, or is busy)
    is shown until the database answers and the app is created again; any other until
    Flowyard is stopped (None)."""
    while True:
        try:
            return _create(settings)
        except START_ERRORS as error:
            problem = _on_page(settings, _explain(settings, error))
        # Printed on the console already (serve_outage and the configuration error): into the file only.
        log.error("Flowyard cannot start: %s", problem.sentence("en"), extra={"console": False})
        if not problem.retryable:
            serve_outage(settings.host, settings.port, problem, retry=None)
            return None
        serve_outage(settings.host, settings.port, problem, retry=lambda: _why_no_answer(settings.database_url),
                     adjust=lambda found: _on_page(settings, found))


def _serve(app: FastAPI, **options: Any) -> bool:
    """Serve the app until Flowyard is stopped; True when it stopped to go back to the choice of the database (the
    first account's page; the owner, 30. 11.)."""
    server = uvicorn.Server(uvicorn.Config(app, **options))
    back = threading.Event()

    def choose_again() -> None:
        back.set()
        server.should_exit = True

    app.state.choose_again = choose_again
    server.run()
    return back.is_set()


def _forget_choice(settings: Settings, app: FastAPI) -> None:
    """Back to *Choose the database*: the choice forgotten, and the SQLite file it made, while (asked again here,
    after the app stopped) no account exists. A database the variable sets is never forgotten."""
    database = app.state.database
    try:
        with database.session() as db:
            empty = accounts.needs_setup(db)
    finally:
        database.dispose()
    if not empty or settings.database_from != "choice":
        return
    (settings.data_dir / dbchoice.FILE).unlink(missing_ok=True)
    sqlite = settings.data_dir / dbchoice.SQLITE_FILE
    if settings.database_url == f"sqlite:///{sqlite}":
        for end in ("", "-wal", "-shm", "-journal", ".migration-lock"):
            sqlite.with_name(sqlite.name + end).unlink(missing_ok=True)


def _ready(settings: Settings) -> tuple[FastAPI, list[str]] | None:
    """The app and its lines for `settings`: the database chosen first when none is (plan 27); None to stop."""
    if settings.database_chosen:
        return _start(settings)
    ready = serve_choice(settings)
    if ready is None:
        return None
    if "error" in ready:
        print(f"Configuration error: {ready['error']}", file=sys.stderr)
        serve_outage(settings.host, settings.port, outage.problem_for(ready["error"]), retry=None)
        return None
    return ready["created"] or _start(ready["settings"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start the Flowyard server.")
    parser.add_argument("--host", help="address to listen on (default FLOWYARD_HOST or 127.0.0.1)")
    parser.add_argument("--port", type=int, help="port to listen on (default FLOWYARD_PORT or 8460)")
    args = parser.parse_args(argv)

    # Everything Flowyard writes (keys, the SQLite database) is for its own user only.
    os.umask(0o077)
    try:
        try:
            settings = load_settings()
        except ConfigError as error:
            print(f"Configuration error: {error}", file=sys.stderr)
            serve_outage(*_outage_address(args), outage.problem_for(error), retry=None)
            return 1
        settings = dataclasses.replace(settings, host=args.host or settings.host, port=args.port or settings.port)
        applog.setup(settings)  # before the database is asked, so a start that fails is in the file too
        while True:
            started = _ready(settings)
            if started is None:
                return 1
            app, lines = started
            settings = app.state.settings
            print("\n".join(lines), flush=True)  # before uvicorn's log, also through a pipe
            log.info("Flowyard %s starts on %s:%s", __version__, settings.host, settings.port)
            # proxy_headers=False: X-Forwarded-* are handled by Flowyard itself, and only from
            # FLOWYARD_TRUSTED_PROXIES (see flowyard/web/__init__.py).
            if not _serve(app, host=settings.host, port=settings.port, proxy_headers=False, log_level="info"):
                return 0
            _forget_choice(settings, app)  # the first account's page went back to the choice of the database
            settings = dataclasses.replace(load_settings(), host=settings.host, port=settings.port)
    except KeyboardInterrupt:  # Ctrl-C while the page was shown, or while waiting for the database
        return 1


if __name__ == "__main__":
    sys.exit(main())
