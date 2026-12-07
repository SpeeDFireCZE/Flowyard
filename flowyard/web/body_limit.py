# SPDX-License-Identifier: AGPL-3.0-or-later
"""Refuses request bodies over the limit before they are read (pure ASGI middleware)."""
from __future__ import annotations

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

MAX_BODY_BYTES = 2 * 1024 * 1024
BODY_METHODS = {"POST", "PUT", "PATCH"}
OWN_LIMIT_PREFIXES = ("/webhook/", "/webhook-uat/", "/webhook-test/")


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_body_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            problem = self._problem(scope)
            if problem is not None:
                status, error = problem
                await JSONResponse({"error": error}, status_code=status)(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def _problem(self, scope: Scope) -> tuple[int, str] | None:
        if scope["path"].startswith(OWN_LIMIT_PREFIXES):
            return None  # webhooks count their bodies as they read them, chunked too (web/webhooks.py)
        headers = Headers(scope=scope)
        length = headers.get("content-length")
        if length is not None:
            if not (length.isascii() and length.isdigit()):
                return 400, "invalid_content_length"
            if int(length) > self.max_body_bytes:
                return 413, "too_large"
        elif scope["method"] in BODY_METHODS and "chunked" in headers.get("transfer-encoding", "").lower():
            return 411, "length_required"
        return None
