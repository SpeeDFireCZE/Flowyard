# SPDX-License-Identifier: AGPL-3.0-or-later
"""ApiLogMiddleware: writes every request made with an API key that exists to the log of API
requests (flowyard.api_log, design of users and API keys, R9), after its answer has gone out.

Only after the answer is its status known (200, 403, ...), and the client has it before the write
begins. Pure ASGI, not @app.middleware: there the body of the answer leaves only once the
middleware returns, so the write would hold every answer up.

It sits inside SecurityMiddleware, which has put the client's address from a trusted proxy in
place, and outside BodyLimitMiddleware and SessionMiddleware, so it also sees what they refuse.
SessionMiddleware leaves the key it found in the request's state (also a disabled one, or one
whose owner may not have keys); a request refused before SessionMiddleware looked (a body over the
limit) has its key looked up here. A key that does not exist is not written.

The write waits for a lock only briefly (Database.quick_session) and is dropped when it cannot be
done: a busy or broken database must not change the answer. A failure is logged (a warning at
most once every quarter of an hour, so a full disk does not fill the log). The rows older than the
retention go by the task Old API requests (Settings → Tasks, plan 31)."""
# Adapted from Jellyscope (jellyscope/web/__init__.py: ApiUsageLog and _record_usage, same author).
from __future__ import annotations

import logging
import time
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import api_log
from ..db import Database, savepoint
from ..models import ApiKey, utcnow
from . import api_auth

log = logging.getLogger("flowyard.web.api_log")

# A failure to write is a warning at most this often; the failures in between only at DEBUG.
WARN_EVERY_SECONDS = 900


class ApiLogMiddleware:
    def __init__(self, app: ASGIApp, database: Database) -> None:
        self.app = app
        self.database = database
        self._warned_at: float | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope).getlist("authorization") if scope["type"] == "http" else []
        if not any(api_auth.is_bearer(value) for value in headers):
            await self.app(scope, receive, send)
            return
        at, began = utcnow(), time.perf_counter()
        status, finished = 500, None

        async def watching_send(message: Message) -> None:
            nonlocal status, finished
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                finished = time.perf_counter()

        try:
            await self.app(scope, receive, watching_send)
        except Exception:
            # An error after the answer began (Starlette raises it again once the 500 is out):
            # written as what the client got, then passed on.
            await self._after(scope, headers, at, status, began, finished)
            raise
        await self._after(scope, headers, at, status, began, finished)

    async def _after(self, scope: Scope, headers: list[str], at: datetime, status: int, began: float,
                     finished: float | None) -> None:
        state = scope.get("state") or {}
        header = headers[0] if len(headers) == 1 else ""  # more than one header is no key
        if "bearer" in state and state.get("api_key") is None:
            return  # SessionMiddleware found no key that exists (or a static file, which it skips)
        client = scope.get("client")
        request = {"at": at, "method": scope["method"], "path": scope["path"], "status": status,
                   "client_ip": client[0] if client else None,
                   "duration_ms": round(((finished or time.perf_counter()) - began) * 1000),
                   "token": api_auth.token_of(header) or None}
        await run_in_threadpool(self._write, state.get("api_key"), header, request)

    def _write(self, key: ApiKey | None, header: str, request: dict) -> None:
        """Write the row (looking the key up when SessionMiddleware did not). A key revoked (or
        whose owner was deleted) since it was found fails the row's foreign key: the row is written
        again without it (R9: every request with a key that existed). Never raises."""
        try:
            with self.database.quick_session() as db:
                if key is None:
                    key = api_auth.resolve(db, header).key
                    if key is None:
                        return
                kept = api_log.LoggedKey.of(key)
                try:
                    with savepoint(db):
                        api_log.record(db, kept, **request)
                except IntegrityError:
                    api_log.record(db, kept, key_gone=True, **request)
        except Exception:  # noqa: BLE001 - the log is an extra; the answer has gone out already
            self._failed("cannot write an API request to the log")

    def _failed(self, what: str) -> None:
        moment = time.monotonic()
        if self._warned_at is None or moment - self._warned_at >= WARN_EVERY_SECONDS:
            self._warned_at = moment
            log.warning(what, exc_info=True)
        else:
            log.debug(what, exc_info=True)
