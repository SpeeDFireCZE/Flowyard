# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who asks, and in which language they are answered: the session or the API key of every request, found once (pure ASGI
middleware; its place among the others is in web/__init__.py)."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect, HTTPConnection, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import api_keys, i18n, instance_settings, preferences, web_sessions
from ..db import Database
from ..models import User, utcnow
from . import api_auth, base
from .base import SESSION_COOKIE, STATIC_PREFIX, client_ip, cookie_name
from .body_limit import WEBHOOK_PREFIXES

log = logging.getLogger("flowyard.web")


class SessionMiddleware:
    """Who is signed in (request.state.viewer, request.state.session_id) and in which
    language the request is answered (i18n's context).

    With `Authorization: Bearer` the request reads through an API key instead, and the cookie is
    not read: request.state.bearer is True, and api_key, principal and api_key_error hold what
    web.api_auth.resolve found (base.require_principal answers from them). Anything but a read
    with a key is refused here, before GuardMiddleware and before its body is read.

    Static files are answered without looking the session up. The last use of a key and of a session is
    recorded after the lookup, now and then, in a transaction of its own that waits for a lock only briefly
    and is skipped when it cannot be written. A session or a key that cannot be looked up is 503, asked
    again in a moment: a busy database must not sign anybody out."""

    NOBODY = {"viewer": None, "session_id": None, "bearer": False, "api_key": None, "principal": None,
              "api_key_error": None}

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

    def _resolve(self, asking: HTTPConnection | None) -> tuple[dict[str, Any] | None, str | None, str]:
        """Who is signed in, by the cookie of the request, their session, and the language of the answer. None: a request
        whose cookies are not read, answered in the instance's language."""
        token = asking.cookies.get(cookie_name(asking, SESSION_COOKIE)) if asking is not None else None
        now, due = utcnow(), False
        try:
            with self.database.session() as db:  # reads only
                found = web_sessions.resolve(db, token)
                viewer = session_id = personal = None
                if found is not None:
                    user, row = found
                    viewer = {"id": user.id, "email": user.email, "name": user.name,
                              "instance_role": user.instance_role, "theme": user.theme,
                              **preferences.look_of(db, user)}  # plan 51; the owner, 7. 12.
                    session_id, personal, due = row.id, user.language, web_sessions.needs_seen(row, now)
                language = self._language(db, personal)
        except Exception as error:  # noqa: BLE001 - a broken database must still allow /healthz and error pages
            if token:
                raise
            if not self.database.away.tells(error):
                log.exception("cannot read the language of the instance")
            return None, None, i18n.FALLBACK_LANGUAGE
        if due:
            self._now_and_then(web_sessions.seen, session_id, now, ip=client_ip(asking), agent=asking.headers.get("user-agent"))
        return viewer, session_id, language

    def _resolve_key(self, header: str) -> tuple[api_auth.KeyResolution, str]:
        """The key and the language of the answer: its owner's for a personal key, else the
        instance's."""
        now = utcnow()
        with self.database.session() as db:  # reads only
            found = api_auth.resolve(db, header)
            owner = found.principal if isinstance(found.principal, User) else None
            language = self._language(db, owner.language if owner is not None else None)
            due = found.error is None and api_keys.needs_touch(found.key, now)
        if due:
            self._now_and_then(api_keys.touch, found.key.id, now)
        return found, language

    def _now_and_then(self, write: Callable[..., None], *given: Any, **more: Any) -> None:
        """When a key or a session was used last, in a transaction of its own that waits for a lock only briefly."""
        try:
            with self.database.quick_session() as db:
                write(db, *given, **more)
        except Exception:  # noqa: BLE001 - only a statistic; the request goes on without it
            log.debug("cannot record the last use of a key or a session", exc_info=True)

    async def _identify(self, scope: Scope) -> tuple[dict[str, Any], str]:
        """What request.state holds about who asks, and the language of the answer."""
        if scope["path"].startswith(STATIC_PREFIX):
            return self.NOBODY, i18n.FALLBACK_LANGUAGE
        if scope["path"].startswith(WEBHOOK_PREFIXES):
            # A webhook is nobody's: its Authorization is the caller's own, its cookies none of ours.
            _viewer, _session, language = await run_in_threadpool(self._resolve, None)
            return self.NOBODY, language
        authorization = Headers(scope=scope).getlist("authorization")
        if any(api_auth.is_bearer(value) for value in authorization):
            # More than one Authorization header is no key either (but still no session).
            found, language = await run_in_threadpool(self._resolve_key,
                                                      authorization[0] if len(authorization) == 1 else "")
            return {**self.NOBODY, "bearer": True, "api_key": found.key, "principal": found.principal,
                    "api_key_error": found.error}, language
        asking = HTTPConnection(scope)
        viewer, session_id, language = await run_in_threadpool(self._resolve, asking)
        if viewer is not None and asking.headers.get("x-flowyard-person", str(viewer["id"])) != str(viewer["id"]):
            viewer = session_id = None  # the editor's page was made for somebody who has signed out since
        return {**self.NOBODY, "viewer": viewer, "session_id": session_id}, language

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        try:
            identity, language = await self._identify(scope)
        except Exception as error:  # noqa: BLE001 - who asks could not be looked up: said so, never "nobody"
            state.update(self.NOBODY)
            answer = await run_in_threadpool(base.unhandled_response, Request(scope, receive), error)
            await answer(scope, receive, send)
            return
        state.update(identity)
        if identity["bearer"] and scope["method"] not in base.READ_METHODS:
            # Keys only read (R11): refused before the Origin and X-Flowyard checks, whatever the
            # path, and before the body is read.
            await JSONResponse(base.SESSION_REQUIRED, status_code=403)(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        with i18n.language(language):
            try:
                await self.app(scope, receive, tracking_send)
            except ClientDisconnect:  # it went away in the middle of its body: there is nobody to answer
                log.debug("the caller of %s went away", scope["path"])
            except Exception as error:
                # Answered here, inside the security and language middleware, so the error page
                # gets the security headers and the reader's language.
                if started:
                    raise
                # In a thread: the side panel of a signed-in reader reads the database. A full pool: 503 (plan 56).
                page = await run_in_threadpool(base.unhandled_response, Request(scope, receive), error)
                await page(scope, receive, send)
