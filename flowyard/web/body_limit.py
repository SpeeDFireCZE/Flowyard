# SPDX-License-Identifier: AGPL-3.0-or-later
"""Refuses request bodies over the limit, and forms in an encoding no form is in, before they are read (pure ASGI
middleware): as JSON for the API and other systems' calls, else as a page of Flowyard's. And a body has BODY_SECONDS to
come, and more only as it comes (SLOWEST), or its request is refused: one could be begun by the hundred and ended days
later."""
from __future__ import annotations

import asyncio
from collections.abc import Callable

from python_multipart.multipart import parse_options_header
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import charsets
from ..i18n_keys import N_

MAX_BODY_BYTES = 2 * 1024 * 1024
BODY_SECONDS = 300.0
SLOWEST = 16 * 1024  # bytes a second a large body (a webhook's or a form's files) comes at least, past BODY_SECONDS
BODY_METHODS = {"POST", "PUT", "PATCH"}
WEBHOOK_PREFIXES = ("/webhook/", "/webhook-uat/", "/webhook-test/")
# What counts its bodies itself as it reads them, chunked too, once it knows who sends them (web/call_bodies.py)
OWN_LIMIT_PREFIXES = (*WEBHOOK_PREFIXES, "/form/", "/form-uat/", "/form-test/", "/fill/")
TOO_LARGE = N_("What you sent is larger than 2 MB. Go back and send less.")


def named_charset(content_type: str) -> bytes:
    """The encoding a Content-Type names; b"" for none (a browser's names none)."""
    return parse_options_header(content_type)[1].get(b"charset", b"")


def strange_charset(content_type: str) -> bool:
    """Whether a Content-Type names an encoding no text is written in, or none at all."""
    named = named_charset(content_type)
    return bool(named) and charsets.of_text(named) is None


def _in_time(receive: Receive) -> Receive:
    """`receive` for a request whose body has to come within BODY_SECONDS, and as long as SLOWEST gives it."""
    ends, whole = asyncio.get_running_loop().time() + BODY_SECONDS, False

    async def timely() -> Message:
        nonlocal ends, whole
        if whole:  # what comes after it: that the caller went away
            return await receive()
        try:
            async with asyncio.timeout_at(ends):
                message = await receive()
        except TimeoutError:
            raise HTTPException(408) from None
        ends += len(message.get("body", b"")) / SLOWEST
        whole = not message.get("more_body", False)
        return message

    return timely


class BodyLimitMiddleware:
    """`page` draws a refusal for a person (web/base.error_response); without it every refusal is JSON."""

    def __init__(self, app: ASGIApp, page: Callable[..., Response] | None = None) -> None:
        self.app, self.page = app, page

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        problem = self._problem(scope) if scope["type"] == "http" else None
        if problem is None:  # of any method: a webhook's DELETE may have a body too
            await self.app(scope, _in_time(receive) if scope["type"] == "http" else receive, send)
            return
        status, error = problem
        if self.page is None or scope["path"].startswith(("/api/", *OWN_LIMIT_PREFIXES)):
            answer: Response = JSONResponse({"error": error}, status_code=status)
        else:  # in a thread: the side panel of a signed-in reader reads the database
            answer = await run_in_threadpool(self.page, Request(scope, receive), status,
                                             TOO_LARGE if status == 413 else None)
        await answer(scope, receive, send)

    @staticmethod
    def _problem(scope: Scope) -> tuple[int, str] | None:
        headers = Headers(scope=scope)
        content_type = headers.get("content-type", "")
        # a form is what anybody may read as one: with a no-break space before its type a webhook's reader still did
        if "multipart/" in content_type.lower() and strange_charset(content_type):
            return 415, "unsupported_charset"
        if scope["path"].startswith(OWN_LIMIT_PREFIXES):
            return None
        # chunks first: they win over a length said beside them, and nobody knows how many come
        if "transfer-encoding" in headers and scope["method"] in BODY_METHODS:
            return 411, "length_required"
        length = headers.get("content-length", "0")
        if not (length.isascii() and length.isdigit()):
            return 400, "invalid_content_length"
        return (413, "too_large") if int(length) > MAX_BODY_BYTES else None
