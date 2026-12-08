# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web application: create_app() and the middleware every request passes.

Order, outside in:
1. SecurityMiddleware - believes X-Forwarded-* only from trusted proxies and adds the
   security headers to every answer (HSTS over https, no-store for the API and for every
   page of a signed-in user).
2. ApiLogMiddleware - writes every request made with an API key that exists to the log of API
   requests after its answer has gone out, also what the next steps refuse (web.api_log_middleware).
3. BodyLimitMiddleware - refuses bodies over 2 MiB before they are read.
4. SessionMiddleware - finds the signed-in user from the session cookie (not for static
   files), with the theme of their pages, sets the language of the request (the user's
   choice, else the instance default once somebody chose it, else English) and turns an
   unhandled error into the 500 page. The session's last use is written apart and skipped
   when the database is busy. A request with `Authorization: Bearer` is an API key instead:
   the cookie is not read at all, the key is looked up (web.api_auth), and anything but a read
   is refused with 403 {"error": "session_required"} before its body is read (keys only read,
   R11). The key's last use is written apart too, at most once a minute.
5. GuardMiddleware - refuses cross-origin writes and API writes without the X-Flowyard
   header; inside the session layer, so a refused page form gets a translated explanation.
"""
from __future__ import annotations

import ipaddress
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import __version__, api_keys, applog, backups, db_pool, dbmigrate, i18n, instance_settings, logship, \
    maintenance, preferences, tasks, watch, web_sessions
from ..config import Settings
from ..custom_steps import registry as custom_registry
from ..db import Database, describe_database_error
from ..files import DiskFileStore
from ..runs import chats, jira_hooks, mailboxes, scheduler, workers
from ..login_throttle import LoginThrottle
from ..models import User, utcnow
from ..secret_box import SecretBox
from ..notifications import events as notification_events
from ..task_jobs import Tools
from . import api, api_auth, auth_oidc, base, editor, login, my_account, overview, status
from . import credentials as credential_pages
from . import custom_steps_pages, oauth2_pages, speculation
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
from .base import SESSION_COOKIE, STATIC_DIR
from .body_limit import BodyLimitMiddleware
from .csrf import CsrfSigner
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
BODY_METHODS = {"POST", "PUT", "PATCH"}
DEFAULT_PORTS = {"http": 80, "https": 443}
# Static files need no session: they are answered without a database lookup and stay cacheable.
STATIC_PREFIX = "/static/"
# Public endpoints called by other systems (webhooks, a later stage) skip the Origin check.
ORIGIN_EXEMPT_PREFIXES = ("/webhook/", "/webhook-uat/", "/webhook-test/")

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


# The pages' own files keep their names from version to version: the browser asks again each time (a 304 when
# nothing changed), so an update shows its look at once (the owner, 5. 12.: the old style sheets stayed). The editor's
# bundle names carry their content's hash and fonts change name with the font: those stay cacheable.
ASKED_AGAIN = ("/static/css/", "/static/js/", "/static/favicon.svg")


BUILT = "/static/editor/assets/"  # the editor's build: its files' names carry their content's hash (Vite)
VERSION = re.compile(rb"(?:^|&)v=[0-9a-f]+(?:&|$)")


def _asked_again(scope: Scope) -> bool:
    return scope["path"].startswith(ASKED_AGAIN)


def _kept_long(scope: Scope) -> bool:
    """A file whose address changes with its content (review of plans 51-54, M9): with its version (base.asset), or
    of the editor's build."""
    return scope["path"].startswith(BUILT) or (
        _asked_again(scope) and VERSION.search(scope.get("query_string", b"")) is not None)


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_proxy_warned = False
UNTRUSTED_PROXY = ("requests come through a proxy at %s that FLOWYARD_TRUSTED_PROXIES does not name: everybody counts "
                   "as that one address (the brake of sign-in stops all of them at once, the log shows the proxy)")


def forget_proxy_warning() -> None:
    """Tests: the warning is said again."""
    global _proxy_warned
    _proxy_warned = False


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
        headers = Headers(scope=scope)
        proto = headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        if proto in ("http", "https"):
            scope["scheme"] = proto
        host = headers.get("x-forwarded-host", "").split(",")[0].strip()
        if host:
            scope["headers"] = [(k, v) for k, v in scope["headers"] if k != b"host"] + [(b"host", host.encode())]
        hops = [hop.strip() for hop in headers.get("x-forwarded-for", "").split(",") if hop.strip()]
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

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if scope.get("scheme") == "https":
                    headers.setdefault("Strict-Transport-Security", HSTS)
                if _no_store(scope):
                    headers.setdefault("Cache-Control", "no-store")
                elif _kept_long(scope):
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

    def _own_origin(self, scope: Scope, headers: Headers) -> Origin | None:
        host = headers.get("host")
        if not host and scope.get("server"):
            host = "{}:{}".format(*scope["server"])
        return _origin(scope.get("scheme") or "http", host) if host else None

    def _problem(self, scope: Scope) -> tuple[int, str] | None:
        method, path = scope["method"], scope["path"]
        if method not in UNSAFE_METHODS:
            return None
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if origin is not None and not path.startswith(ORIGIN_EXEMPT_PREFIXES):
            claimed, own = _claimed_origin(origin), self._own_origin(scope, headers)
            if claimed is None or claimed not in (own, self.public_origin):
                log.warning("refused %s %s: it came from %s, but this server sees itself as %s; behind a "
                            "reverse proxy set FLOWYARD_PUBLIC_URL to the address people use",
                            method, path, origin, "{}://{}:{}".format(*own) if own else "an unknown address")
                return 403, "forbidden"
        if path.startswith("/api/"):
            # On top of SameSite=Lax: a browser cannot send this header cross-site without a
            # CORS preflight, which Flowyard never allows.
            if headers.get("x-flowyard") != "1":
                return 403, "forbidden"
            content_type = headers.get("content-type", "").split(";")[0].strip().lower()
            if method in BODY_METHODS and content_type != "application/json":
                return 415, "unsupported_media_type"
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if maintenance.on() and (scope["method"] in UNSAFE_METHODS or _writes_on_get(scope["path"])):  # plan 48
            await _paused_answer(scope, receive, send)
            return
        problem = self._problem(scope)
        if problem is None:
            await self.app(scope, receive, send)
            return
        status_code, error = problem
        if scope["path"].startswith("/api/"):
            response = JSONResponse({"error": error}, status_code=status_code)
        else:  # in a thread: the side panel of a signed-in reader reads the database
            response = await run_in_threadpool(base.render, Request(scope, receive), "error.html", {
                "status_code": status_code, "title": base.ERROR_TITLES.get(status_code, base.SERVER_ERROR_TITLE),
                "detail": FOREIGN_ORIGIN_DETAIL if status_code == 403 else None}, status_code=status_code)
        await response(scope, receive, send)


# Addresses that write even when read (review of plans 48 and 49, I2): a webhook of any method, the callbacks of
# OAuth2 and OpenID Connect. Paused while the database moves.
_PAUSED_ON_GET = re.compile(r"/(webhook(-uat|-test)?/.*|credentials/oauth2/callback|auth/oidc/[^/]+/callback)")


def _writes_on_get(path: str) -> bool:
    return _PAUSED_ON_GET.fullmatch(path) is not None


async def _paused_answer(scope: Scope, receive: Receive, send: Send) -> None:
    """503 with Retry-After and the maintenance's words: JSON for the API and the webhooks, the page otherwise."""
    headers = {"Retry-After": maintenance.RETRY_AFTER}
    words = i18n.translate(maintenance.MOVING)
    if scope["path"].startswith(("/api/", "/webhook")):
        response: Response = JSONResponse({"error": "maintenance", "message": words}, status_code=503, headers=headers)
    else:
        response = await run_in_threadpool(base.render, Request(scope, receive), "error.html", {
            "status_code": 503, "title": base.ERROR_TITLES.get(503, base.SERVER_ERROR_TITLE), "detail": maintenance.MOVING},
            status_code=503)
        response.headers.update(headers)
    await response(scope, receive, send)


class SessionMiddleware:
    """Who is signed in (request.state.viewer, request.state.session_id) and in which
    language the request is answered (request.state.language and i18n's context).

    With `Authorization: Bearer` the request reads through an API key instead, and the cookie is
    not read: request.state.bearer is True, and api_key, principal and api_key_error hold what
    web.api_auth.resolve found (base.require_principal answers from them). Anything but a read
    with a key is refused here, before GuardMiddleware and before its body is read.

    Static files are answered without looking the session up. The last use of a session or a
    key is recorded after the lookup, in a transaction of its own that waits for a lock only
    briefly and is skipped when it cannot be written: a busy database must not sign anybody
    out."""

    def __init__(self, app: ASGIApp, database: Database) -> None:
        self.app = app
        self.database = database

    @staticmethod
    def _language(db: Session, personal: str | None) -> str:
        """The user's own language, else instance_settings.instance_language (the stored
        default, else English)."""
        if personal in i18n.LANGUAGES:
            return personal
        return instance_settings.instance_language(db)

    def _resolve(self, token: str | None) -> tuple[dict[str, Any] | None, str | None, str]:
        now = utcnow()
        try:
            with self.database.session() as db:  # reads only
                found = web_sessions.resolve(db, token, now=now)
                viewer = session_id = personal = None
                due = False
                if found is not None:
                    user, row = found
                    viewer = {"id": user.id, "email": user.email, "name": user.name,
                              "instance_role": user.instance_role, "theme": user.theme,
                              **preferences.look_of(db, user)}  # plan 51; the owner, 7. 12.
                    session_id, personal = row.id, user.language
                    due = web_sessions.needs_touch(row, now)
                language = self._language(db, personal)
        except Exception:  # noqa: BLE001 - a broken database must still allow /healthz and error pages
            log.exception("cannot resolve the session")
            return None, None, i18n.FALLBACK_LANGUAGE
        if due:
            self._touch(session_id, now)
        return viewer, session_id, language

    def _touch(self, session_id: str, now: datetime) -> None:
        try:
            with self.database.quick_session() as db:
                web_sessions.touch(db, session_id, now)
        except Exception:  # noqa: BLE001 - only a statistic; the request goes on without it
            log.debug("cannot record the last use of a session", exc_info=True)

    def _resolve_key(self, header: str) -> tuple[api_auth.KeyResolution, str]:
        """The key and the language of the answer: its owner's for a personal key, else the
        instance's. A broken database refuses the key (the route could not answer anyway)."""
        now = utcnow()
        try:
            with self.database.session() as db:  # reads only
                found = api_auth.resolve(db, header)
                owner = found.principal if isinstance(found.principal, User) else None
                language = self._language(db, owner.language if owner is not None else None)
                due = found.error is None and api_keys.needs_touch(found.key, now)
        except Exception:  # noqa: BLE001 - /healthz and the error pages still answer
            log.exception("cannot resolve the API key")
            return api_auth.KeyResolution(None, None, "invalid"), i18n.FALLBACK_LANGUAGE
        if due:
            self._touch_key(found.key.id, now)
        return found, language

    def _touch_key(self, key_id: int, now: datetime) -> None:
        try:
            with self.database.quick_session() as db:
                api_keys.touch(db, key_id, now)
        except Exception:  # noqa: BLE001 - only a statistic; the request goes on without it
            log.debug("cannot record the last use of an API key", exc_info=True)

    async def _identify(self, scope: Scope) -> dict[str, Any]:
        """What request.state holds about who asks."""
        nobody = {"viewer": None, "session_id": None, "bearer": False, "api_key": None, "principal": None,
                  "api_key_error": None}
        if scope["path"].startswith(STATIC_PREFIX):
            return {**nobody, "language": i18n.FALLBACK_LANGUAGE}
        if scope["path"].startswith(webhooks.PREFIXES):
            # A webhook is nobody's: its Authorization is the caller's own, its cookies none of ours.
            _viewer, _session, language = await run_in_threadpool(self._resolve, None)
            return {**nobody, "language": language}
        authorization = Headers(scope=scope).getlist("authorization")
        if any(api_auth.is_bearer(value) for value in authorization):
            # More than one Authorization header is no key either (but still no session).
            found, language = await run_in_threadpool(self._resolve_key,
                                                      authorization[0] if len(authorization) == 1 else "")
            return {**nobody, "language": language, "bearer": True, "api_key": found.key,
                    "principal": found.principal, "api_key_error": found.error}
        viewer, session_id, language = await run_in_threadpool(
            self._resolve, HTTPConnection(scope).cookies.get(SESSION_COOKIE))
        return {**nobody, "viewer": viewer, "session_id": session_id, "language": language}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        identity = await self._identify(scope)
        scope.setdefault("state", {}).update(identity)
        if identity["bearer"] and scope["method"] not in base.READ_METHODS:
            # Keys only read (R11): refused before the Origin and X-Flowyard checks, whatever the
            # path, and before the body is read.
            await JSONResponse(base.SESSION_REQUIRED, status_code=403)(scope, receive, send)
            return
        language = identity["language"]
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        with i18n.language(language):
            try:
                await self.app(scope, receive, tracking_send)
            except Exception as error:
                # Answered here, inside the security and language middleware, so the error page
                # gets the security headers and the reader's language.
                if started:
                    raise
                # In a thread: the side panel of a signed-in reader reads the database. A full pool: 503 (plan 56).
                page = await run_in_threadpool(base.unhandled_response, Request(scope, receive), error)
                await page(scope, receive, send)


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
        #    while nothing is encrypted, or refuse.
        instance_settings.check_encryption_key_before_migration(database, key, key_file)
        if settings.auto_migrate:
            backups.before_migration(settings)  # plan 31: a database with data, once per starting revision
            migration = dbmigrate.upgrade_to_head(settings.database_url)
        else:
            dbmigrate.check_revision(settings.database_url)
            head = dbmigrate.head_revision()
            migration = (head, head)
        instance_settings.check_encryption_key(database, key, key_file)
    except SQLAlchemyError as error:
        raise describe_database_error(settings.database_url, error) from error
    return migration


def _follow_log_rotation(database: Database) -> None:
    """Rotate the log file as Settings → Log says (the defaults while the settings cannot be read)."""
    try:
        with database.session() as db:
            applog.apply_rotation(instance_settings.log_max_mb(db), instance_settings.log_backups(db))
    except Exception:  # noqa: BLE001 - the log keeps its default rotation; the start goes on
        log.warning("the log rotation could not be read from the settings", exc_info=True)


def create_app(settings: Settings, *, database: Database | None = None) -> FastAPI:
    own_database = database is None
    backups.apply_pending(settings)  # a restore Settings asked for (plan 30): before the database opens
    database = database or Database(settings.database_url)
    try:
        migration = _prepare_database(settings, database)
        backups.record_restore(database, data_dir=settings.data_dir)  # how it ended, once migrated
        tasks.release_own(database, settings)  # what this host's process held before the restart (review M1)
        db_pool.apply_saved(database, settings.workers)  # PostgreSQL's pool as Settings → Database sets it (plan 56)
        custom_registry.refresh_from(database)  # the custom steps installed (plan 59)
    except Exception:
        if own_database:
            database.dispose()
        raise

    applog.setup(settings)
    _follow_log_rotation(database)
    if settings.ldap_demo_file is not None:
        log.warning("FLOWYARD_LDAP_DEMO_FILE is set: sign-in through LDAP asks the demo directory %s, not a "
                    "server. It is for trying LDAP out, never for real use.", settings.ldap_demo_file)

    files = DiskFileStore(settings.data_dir / "files")  # the files of runs (design of runs, B12)
    runners = workers.Workers(database, settings, files)  # the threads that run workflows (B5)
    schedules = scheduler.Scheduler(database, wake=runners.wake)  # the step Schedule (B3)
    box = SecretBox([settings.encryption_key])
    mail = mailboxes.MailPoller(database, files, box, wake=runners.wake)  # plan 23
    talks = chats.ChatPoller(database, files, box, wake=runners.wake)  # plan 36
    hooks = jira_hooks.JiraHooks(database, box, settings.public_origin)  # Jira's webhooks (plan 70)
    # Settings → Tasks (plans 30, 31): Backup, the upkeep of runs (B9), the trash, the API log, the log's rotation
    maintenance = tasks.TaskRunner(database, settings, Tools(files, box))
    shipper = logship.Shipper(database, settings, box)  # Settings → Log: the log sent on (plan 42)
    watcher = watch.Watch(database, settings)  # a full disk, a slow database told (plan 55)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        applog.attach_server_logs()  # uvicorn has set up its loggers by now
        try:
            shipper.configure()
        except Exception:  # noqa: BLE001 - the log sent on is an aid: Flowyard starts without it
            logging.getLogger("flowyard").exception("the log could not be sent on")
        notification_events.start(database, box, settings.public_origin)  # plan 31
        maintenance.start()  # with no workers too, as the trash's cleaner before it
        watcher.start()
        runners.start()
        if settings.workers:  # no workers: nothing would run what it queues (the tests' default)
            schedules.start()
            for poller in (mail, talks, hooks):  # the mailboxes, the chats, Jira's webhooks
                poller.start()
        yield
        notification_events.stop()  # what waits is sent before the stop (review M15)
        maintenance.stop()
        watcher.stop()
        for poller in (mail, talks, hooks):
            poller.stop()
        schedules.stop()
        runners.stop(grace=30)  # what does not finish by then ends as interrupted
        shipper.stop()
        database.dispose()

    # No public API documentation: /docs, /redoc and /openapi.json would show every route
    # to anyone, signed in or not. The description of the API is GET /api/v1/openapi.json, for a
    # session or a key (web.api).
    app = FastAPI(title="Flowyard", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.settings = settings
    app.state.database = database
    app.state.migration = migration  # (revision before, after) for the start-up summary
    app.state.throttle = LoginThrottle()
    app.state.oidc_starts = auth_oidc.starts_limiter()  # audit of 5. 12.: starts through a provider, per client
    app.state.name_steps = login.name_steps_limiter()  # and the name steps of sign-in
    app.state.csrf = CsrfSigner(settings.secret_key)
    app.state.secret_box = SecretBox([settings.encryption_key])
    app.state.files = files
    app.state.logship = shipper
    app.state.workers = runners
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    base.install_error_handlers(app)
    for module in (status, overview, project_pages, workflow_pages, run_pages, webhooks, insights_pages, editor, login,
                   oauth2_pages, credential_pages, groups_page, password_pages, form_pages, approval_pages, fill_pages,
                   variable_pages, auth_oidc, my_account, settings_pages, custom_steps_pages, speculation, api_projects,
                   api_members, api_workflows, api_runs, api_insights, api_pins, api_lookups, api_workflow_files,
                   api_users, api_groups, api_keys_routes, api_credentials, api):
        app.include_router(module.router)
    app.add_middleware(GuardMiddleware, settings=settings)
    app.add_middleware(SessionMiddleware, database=database)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(ApiLogMiddleware, database=database)
    app.add_middleware(SecurityMiddleware, settings=settings)
    return app
