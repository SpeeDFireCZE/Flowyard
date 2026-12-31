# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web application: create_app() and the middleware every request passes.

Order, outside in:
1. SecurityMiddleware - believes X-Forwarded-* only from trusted proxies and adds the
   security headers to every answer (HSTS over https, no-store for the API and for every
   page of a signed-in user); a HEAD is answered as its GET, without the body.
2. ApiLogMiddleware - writes every request made with an API key that exists to the log of API
   requests after its answer has gone out, also what the next steps refuse (web.api_log_middleware).
3. SessionMiddleware - finds the signed-in user from the session cookie (not for static
   files), with the theme of their pages, sets the language of the request (the user's
   choice, else the instance default once somebody chose it, else English) and turns an
   unhandled error into the 500 page (503 while the database is busy or away: never "nobody is
   signed in"). A request with `Authorization: Bearer` is an API key instead:
   the cookie is not read at all, the key is looked up (web.api_auth), and anything but a read
   is refused with 403 {"error": "session_required"} before its body is read (keys only read,
   R11). The key's last use is written apart, at most once a minute, and skipped when the database is busy.
4. BodyLimitMiddleware - refuses bodies over 2 MiB before they are read.
5. GuardMiddleware - refuses cross-origin writes and API writes without the X-Flowyard
   header; inside the session layer, so a refused page form gets a translated explanation.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import __version__, applog, backups, db_pool, dbmigrate, i18n, instance_settings, log_rotation, logship, \
    maintenance, restart, tasks, watch
from ..config import Settings
from ..custom_steps import registry as custom_registry
from ..db import Database, describe_database_error
from ..files import DiskFileStore
from ..runs import chats, jira_hooks, mailboxes, scheduler, workers
from ..login_throttle import ClientLimit, LoginThrottle
from ..secret_box import SecretBox
from ..notifications import events as notification_events
from ..password_links import Askings
from ..task_jobs import Tools
from . import api, auth_oidc, base, editor, login, my_account, overview, status
from . import credentials as credential_pages
from . import custom_steps_pages, forwarded, oauth2_pages, speculation
from . import approval_pages, fill_pages, form_pages, groups_page, password_pages, variable_pages
from . import projects as project_pages
from . import settings as settings_pages
from . import workflows as workflow_pages
from . import runs as run_pages
from . import webhooks
from . import insights as insights_pages
from .api import credentials as api_credentials
from .api import groups as api_groups
from .api import keys as api_keys_routes
from .api import members as api_members
from .api import projects as api_projects
from .api import users as api_users
from .api import workflows as api_workflows
from .api import runs as api_runs
from .api import insights as api_insights
from .api import pins as api_pins
from .api import lookups as api_lookups
from .api import workflow_files as api_workflow_files
from .api_log_middleware import ApiLogMiddleware
from .asking import Asking
from .base import STATIC_DIR, STATIC_PREFIX
from .body_limit import BODY_METHODS, WEBHOOK_PREFIXES, BodyLimitMiddleware
from .csrf import CsrfSigner
from .session_middleware import SessionMiddleware
from .webhook_misses import Misses
from ..i18n_keys import N_

log = logging.getLogger("flowyard.web")

SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; object-src 'none'; script-src 'self'; style-src 'self'; "
                                "img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}
# Only on answers over https (also through a trusted proxy). Without includeSubDomains: Flowyard
# on one subdomain must not force https on the other sites of the domain.
HSTS = "max-age=31536000"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
DEFAULT_PORTS = {"http": 80, "https": 443}
Origin = tuple[str, str, int]


def _origin(scheme: str, netloc: str) -> Origin | None:
    """(scheme, host, port) with the default port filled in; None if it cannot be parsed."""
    scheme = scheme.lower()
    try:
        parts = urlsplit(f"{scheme}://{netloc}")
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname:
        return None
    return scheme, parts.hostname.lower().rstrip("."), port or DEFAULT_PORTS.get(scheme, 0)


def _claimed_origin(value: str) -> Origin | None:
    value = value.strip()
    if "://" not in value:
        return None
    scheme, rest = value.split("://", 1)
    if any(ch in rest for ch in "/?#@"):
        return None
    return _origin(scheme, rest)


def _networks(entries: tuple[str, ...]) -> list[Any]:
    return [ipaddress.ip_network(entry, strict=False) for entry in entries]


def _in_networks(address: str, networks: list[Any]) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in network for network in networks)


def _no_store(scope: Scope) -> bool:
    """The API, and every answer to a signed-in user: after sign-out the Back button on a
    shared computer must not show the pages from the browser's cache. Static files stay
    cacheable."""
    path = scope["path"]
    if path.startswith("/api/"):
        return True
    return not path.startswith(STATIC_PREFIX) and scope.get("state", {}).get("viewer") is not None


# The pages' own files keep their names from version to version: at an address without their version (base.asset) the
# browser asks again each time (a 304 when nothing changed; the owner, 5. 12.: the old style sheets stayed). The fonts
# change name with the font: those stay cacheable.
ASKED_AGAIN = ("/static/css/", "/static/js/", "/static/favicon.svg")
BUILT = "/static/editor/assets/"  # the editor's build: its files' names carry their content's hash (Vite)
VERSION = re.compile(rb"(?:^|&)v=([0-9a-f]+)(?:&|$)")


def _asked_again(scope: Scope) -> bool:
    return scope["path"].startswith(ASKED_AGAIN)


def _kept_long(scope: Scope, status: int) -> bool:
    """A file whose address changes with its content (review of plans 51-54, M9): with its version (base.asset), as the
    file is now, or of the editor's build; never a "not found" (audit of 24. 12.: a browser kept it for a year)."""
    if status not in (200, 206, 304):
        return False
    if scope["path"].startswith(BUILT):
        return True
    named = VERSION.search(scope.get("query_string", b"")) if _asked_again(scope) else None
    return named is not None and named[1].decode() == base.version_of(scope["path"])


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_proxy_warned = False
UNTRUSTED_PROXY = ("requests come through a proxy at %s that FLOWYARD_TRUSTED_PROXIES does not name: everybody counts "
                   "as that one address (the brake of sign-in stops all of them at once, the log shows the proxy)")


def _warn_of_untrusted_proxy(scope: Scope, address: str) -> None:
    """Said once (audit of 5. 12., M2): a forwarded address from a private or loopback client that is no trusted
    proxy. An address from the internet may send the header as it likes: never said for one."""
    global _proxy_warned
    if _proxy_warned or not any(name == b"x-forwarded-for" for name, _value in scope["headers"]):
        return
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return
    if ip.is_private or ip.is_loopback:
        _proxy_warned = True
        log.warning(UNTRUSTED_PROXY, address)


class SecurityMiddleware:
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.proxies = _networks(settings.trusted_proxies)

    def _apply_forwarded(self, scope: Scope) -> None:
        """Requests from a trusted proxy: take scheme, host and client address from its headers."""
        client = scope.get("client")
        if not client or not self.proxies or not _in_networks(client[0], self.proxies):
            if client:
                _warn_of_untrusted_proxy(scope, client[0])
            return
        proto, host, hops = forwarded.said(Headers(scope=scope))
        if proto in ("http", "https"):
            scope["scheme"] = proto
        if host:
            scope["headers"] = [(k, v) for k, v in scope["headers"] if k != b"host"] + [(b"host", host.encode())]
        for hop in reversed(hops):  # the nearest address that is not one of our proxies
            try:
                ipaddress.ip_address(hop)
            except ValueError:
                break  # garbage in the chain: believe nothing beyond the proxy itself
            if not _in_networks(hop, self.proxies):
                scope["client"] = (hop, 0)
                break

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if _CONTROL.search(scope["path"]):
            # no address of Flowyard's has one (audit of 5. 12., operations I1 and M3): a %0A in the path wrote a
            # line of its own into the log, and matched a route its rule (the pause of a move) did not
            await Response("Bad request", status_code=400, media_type="text/plain")(scope, receive, send)
            return
        self._apply_forwarded(scope)
        # A monitor asks with HEAD, and every page answered 405. Not where a GET does something, nor the files' own way.
        head = scope["method"] == "HEAD" and not scope["path"].startswith(STATIC_PREFIX) \
            and not _writes_on_get(scope["path"])
        if head:
            scope = {**scope, "method": "GET"}

        async def send_with_headers(message: Message) -> None:
            if head and message["type"] == "http.response.body":
                message = {**message, "body": b""}
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if scope.get("scheme") == "https":
                    headers.setdefault("Strict-Transport-Security", HSTS)
                if _no_store(scope):
                    headers.setdefault("Cache-Control", "no-store")
                elif _kept_long(scope, message["status"]):
                    headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
                elif _asked_again(scope):  # without its version (base.asset): asked again
                    headers.setdefault("Cache-Control", "no-cache")
                speculation.headers_for(scope, headers)
            await send(message)

        await self.app(scope, receive, send_with_headers)


FOREIGN_ORIGIN_DETAIL = N_("This request came from another address than the one this server sees itself at. "
                           "Behind a reverse proxy, set FLOWYARD_PUBLIC_URL to the address people use.")


class GuardMiddleware:
    """Refuses cross-origin writes and API writes without the X-Flowyard header."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.public_origin = _claimed_origin(settings.public_origin) if settings.public_origin else None
        self.sparing = applog.Sparing()

    def _own_origin(self, scope: Scope, headers: Headers) -> Origin | None:
        host = headers.get("host")
        if not host and scope.get("server"):
            host = "{}:{}".format(*scope["server"])
        return _origin(scope.get("scheme") or "http", host) if host else None

    def _refusal(self, scope: Scope) -> int | None:
        """The status the request is refused with, None when it goes on."""
        method, path = scope["method"], scope["path"]
        if method not in UNSAFE_METHODS:
            return None
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if origin is not None and not path.startswith(WEBHOOK_PREFIXES):  # other systems call those
            claimed, own = _claimed_origin(origin), self._own_origin(scope, headers)
            if claimed is None or claimed not in (own, self.public_origin):
                if (more := self.sparing.more("refused")) is not None:
                    log.warning("refused %s %s: it came from %s, but this server sees itself as %s; behind a "
                                "reverse proxy set FLOWYARD_PUBLIC_URL to the address people use%s", method, applog.shown_path(path),
                                applog.shown(origin), "{}://{}:{}".format(*own) if own else "an unknown address", more)
                return 403
        if path.startswith("/api/"):
            # On top of SameSite=Lax: a browser cannot send this header cross-site without a
            # CORS preflight, which Flowyard never allows.
            if headers.get("x-flowyard") != "1":
                return 403
            content_type = headers.get("content-type", "").split(";")[0].strip().lower()
            if method in BODY_METHODS and content_type != "application/json":
                return 415
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if maintenance.on() and (scope["method"] in UNSAFE_METHODS or _writes_on_get(scope["path"])):  # plan 48
            await _paused_answer(scope, receive, send)
            return
        refused = self._refusal(scope)
        if refused is None:
            await self.app(scope, receive, send)
            return
        # in a thread: the side panel of a signed-in reader reads the database
        response = await run_in_threadpool(base.error_response, Request(scope, receive), refused, FOREIGN_ORIGIN_DETAIL)
        await response(scope, receive, send)


# Addresses that write even when read (review of plans 48 and 49, I2): a webhook of any method, the callbacks of
# OAuth2 and OpenID Connect, an export (its audit). Paused while the database moves.
_PAUSED_ON_GET = re.compile(r"/(webhook(-uat|-test)?/.*|credentials/oauth2/callback|auth/oidc/[^/]+/callback"
                            r"|(api/v1/)?workflows/[^/]+/export)")


def _writes_on_get(path: str) -> bool:
    return _PAUSED_ON_GET.fullmatch(path) is not None


async def _paused_answer(scope: Scope, receive: Receive, send: Send) -> None:
    """503 with Retry-After and the maintenance's words: JSON for the API and the webhooks, the page otherwise."""
    if scope["path"].startswith(("/api/", "/webhook")):
        response: Response = JSONResponse({"error": "maintenance", "message": i18n.translate(maintenance.MOVING)}, 503)
    else:
        response = await run_in_threadpool(base.error_response, Request(scope, receive), 503, maintenance.MOVING)
    response.headers["Retry-After"] = maintenance.RETRY_AFTER
    await response(scope, receive, send)


class _PageFiles(StaticFiles):
    """The pages' files, but for what begins with a dot: beside the editor's build Vite writes which version it is of."""

    def lookup_path(self, path: str) -> tuple[str, os.stat_result | None]:
        return ("", None) if "/." in f"/{path}" else super().lookup_path(path)


def _prepare_database(settings: Settings, database: Database) -> tuple[str | None, str]:
    """Check the encryption key and bring the schema to this Flowyard's revision. Returns the
    revisions before and after. A database error of any step - the first one is the first to
    touch the database - becomes db.DatabaseUnavailable, which says why and what to do."""
    key, key_file = settings.encryption_key, settings.data_dir / "encryption_key"
    try:
        # The order matters:
        # 1. An existing database: refuse a key that cannot decrypt its values before touching the
        #    schema, so a start with the wrong key leaves the database as it was (going back to an
        #    older Flowyard needs no downgrade). A new, empty database has nothing to check yet.
        # 2. Migrate - or, with FLOWYARD_AUTO_MIGRATE=0, refuse a database at another revision.
        # 3. On the migrated schema: record the key id on the first start, take a new key over
        #    while nothing is encrypted, write anew what a kept key wrote (key_change), or refuse.
        instance_settings.check_encryption_key_before_migration(database, key, key_file)
        if settings.auto_migrate:
            backups.before_migration(settings)  # plan 31: a database with data, once per starting revision
            migration = dbmigrate.upgrade_to_head(settings.database_url)
        else:
            dbmigrate.check_revision(settings.database_url)
            head = dbmigrate.head_revision()
            migration = (head, head)
        anew, _unread = instance_settings.check_encryption_key(database, key, key_file)
        if anew:
            log.warning("%d stored value(s) that the encryption key before wrote are written with this instance's key now", anew)
    except SQLAlchemyError as error:
        raise describe_database_error(settings.database_url, error) from error
    return migration


def _follow_log_rotation(database: Database) -> None:
    """Rotate the log file as Settings → Log says; while that cannot be read at the usual size, and no older file goes."""
    try:
        with database.session() as db:
            log_rotation.follow(db)
    except Exception:  # noqa: BLE001 - the start goes on
        applog.apply_rotation(applog.DEFAULT_MAX_MB, log_rotation.BACKUPS[1])
        log.warning("the log rotation could not be read from the settings", exc_info=True)


def create_app(settings: Settings) -> FastAPI:
    backups.apply_pending(settings)  # a restore Settings asked for (plan 30): before the database opens
    database = Database(settings.database_url)
    try:
        migration = _prepare_database(settings, database)
        backups.record_applied(database, settings.data_dir)  # how it ended, once migrated
        tasks.release_own(database, settings)  # what this host's process held before the restart (review M1)
        db_pool.apply_saved(database, workers.count_for(database, settings))  # Settings → Database's pool (plan 56)
        custom_registry.refresh_from(database)  # the custom steps installed (plan 59)
    except Exception:
        database.dispose()
        raise

    applog.setup(settings)
    _follow_log_rotation(database)
    if settings.ldap_demo_file is not None:
        log.warning("FLOWYARD_LDAP_DEMO_FILE is set: sign-in through LDAP asks the demo directory %s, not a "
                    "server. It is for trying LDAP out, never for real use.", settings.ldap_demo_file)
    if editor.of_another_version():
        log.warning("The workflow editor was built for another version of Flowyard: build it again (npm --prefix frontend "
                    "run build).")

    files = DiskFileStore(settings.data_dir / "files")  # the files of runs (design of runs, B12)
    runners = workers.Workers(database, settings, files)  # the threads that run workflows (B5)
    schedules = scheduler.Scheduler(database, wake=runners.wake)  # the step Schedule (B3)
    box = SecretBox(settings.encryption_key)
    mail = mailboxes.poller(database, files, box, wake=runners.wake)  # plan 23
    talks = chats.poller(database, box, wake=runners.wake)  # plan 36
    hooks = jira_hooks.JiraHooks(database, box, settings.public_origin)  # Jira's webhooks (plan 70)
    pollers = (mail, talks, hooks)
    # Settings → Tasks (plans 30, 31): Backup, the upkeep of runs (B9), the trash, the rotation of the logs
    chores = tasks.TaskRunner(database, settings, Tools(files, box))
    logs = logship.Feeds(database, settings, box)  # Settings → Log: what of them is sent on (plans 42 and 85)
    watcher = watch.Watch(database, settings, stuck=runners.behind.steps)  # a full disk, a slow database (plan 55), a stuck step (98) told

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        applog.attach_server_logs()  # uvicorn has set up its loggers by now
        logs.start()
        notification_events.start(database, box, settings.public_origin)  # plan 31
        chores.start()  # with no workers too
        watcher.start()
        runners.start()
        if runners.count:  # no workers: nothing would run what it queues (the tests' default)
            schedules.start()
            for poller in pollers:
                poller.start()
        yield
        # the notices after all that may fail meanwhile: what waits is sent before the stop (review M15)
        restart.end_all(chores.stop, watcher.stop, *(one.stop for one in pollers), schedules.stop, runners.stop,
                        notification_events.stop, logs.stop, database.dispose)

    # No public API documentation: /docs, /redoc and /openapi.json would show every route
    # to anyone, signed in or not. The description of the API is GET /api/v1/openapi.json, for a
    # session or a key (web.api).
    app = FastAPI(title="Flowyard", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.settings = settings
    app.state.database = database
    app.state.migration = migration  # (revision before, after) for the start-up summary
    app.state.throttle = LoginThrottle()
    app.state.password_tries = ClientLimit(limit=10, window_seconds=60)  # a form's password, a webhook's (each its own)
    app.state.unknown_links = ClientLimit(limit=30, window_seconds=60)  # addresses of requests nobody made
    app.state.oidc_starts = auth_oidc.starts_limiter()  # audit of 5. 12.: starts through a provider, per client
    app.state.name_steps = login.name_steps_limiter()  # and the name steps of sign-in
    app.state.refusals_said = login.refusals_said()
    app.state.askings = Askings()  # forgotten passwords
    app.state.webhook_misses = Misses()
    app.state.sparing = applog.Sparing()  # the log's lines that anybody can cause
    app.state.no_update = None  # when and why this server cannot update itself, as asked last (navigation.py)
    app.state.move_failure = None  # why the last move of the database stopped
    app.state.restarting = False
    app.state.choose_again = None  # run.py's way back to the choice of the database
    app.state.asking = Asking()  # what asks other servers for a person who waits
    app.state.checking = Asking()  # what compiles the code of a workflow for one
    app.state.csrf = CsrfSigner(settings.secret_key)
    app.state.secret_box = box
    app.state.files = files
    app.state.logs = logs
    app.state.pollers = pollers
    app.state.workers = runners
    app.mount("/static", _PageFiles(directory=str(STATIC_DIR)), name="static")
    base.install_error_handlers(app)
    for module in (status, overview, project_pages, workflow_pages, run_pages, webhooks, insights_pages, editor, login,
                   oauth2_pages, credential_pages, groups_page, password_pages, form_pages, approval_pages, fill_pages,
                   variable_pages, auth_oidc, my_account, settings_pages, custom_steps_pages, speculation, api_projects,
                   api_members, api_workflows, api_runs, api_insights, api_pins, api_lookups, api_workflow_files,
                   api_users, api_groups, api_keys_routes, api_credentials, api):
        app.include_router(module.router)
    app.add_middleware(GuardMiddleware, settings=settings)
    app.add_middleware(BodyLimitMiddleware, page=base.error_response)
    app.add_middleware(SessionMiddleware, database=database)
    app.add_middleware(ApiLogMiddleware, database=database)
    app.add_middleware(SecurityMiddleware, settings=settings)
    return app
