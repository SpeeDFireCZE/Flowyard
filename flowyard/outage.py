# SPDX-License-Identifier: AGPL-3.0-or-later
# Adapted from Jellyscope (same author).
"""The page Flowyard shows when it cannot start, instead of exiting.

Exiting helps nobody in a container: with a restart policy Docker starts Flowyard again and
again, the browser only says that it cannot connect, and the reason is in a log nobody was
sent to. So run.py serves this page on Flowyard's address instead: every path answers 503
(Service Unavailable, so a health check sees the problem too) with what is wrong and what to
do about it, and /healthz answers {"status": "unavailable"}.

The page is in the language the browser asks for, with the English original below it: the
interface language Flowyard was set to is stored in the database, which may be the very thing
that cannot be read.

The page is open to anyone who reaches the server, so it says less than the console: never the
database URL, nor PostgreSQL's host, port, user or database (db.DatabaseUnavailable's page
sentence); the console and the log keep them, the URL redacted. It keeps what the owner acts on:
the GRANT to run (it names the PostgreSQL user), and for SQLite the file or folder and the user
id Flowyard runs as (for the chown).

While Flowyard waits for the database, run.serve_outage swaps the problem the page shows
(app.state.problem) when the database fails for another reason."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import i18n
from .config import ConfigError
from .db import DatabaseUnavailable
from .dbmigrate import DatabaseTooNew, DatabaseTooOld, ForeignKeyViolation
from .i18n_keys import N_
from .instance_settings import EncryptionKeyChanged
from .web import SECURITY_HEADERS
from .web.base import DEFAULT_THEME, STATIC_DIR, templates

TITLE = N_("Flowyard cannot start")
# The error's own English words, shown as they are in every language (the note is for translators).
ENGLISH_MESSAGE = N_("{message}#the English message of an error, shown as it is")
TRIES_AGAIN = N_("Flowyard tries again every few seconds and starts by itself once the database answers. "
                 "Then reload this page.")
RESTART = N_("Once it is fixed, restart Flowyard (in Docker: docker compose restart).")
EXPLANATIONS: tuple[tuple[type[BaseException] | tuple[type[BaseException], ...], str], ...] = (
    # EncryptionKeyChanged before ConfigError, of which it is one.
    (EncryptionKeyChanged, N_("The encryption key is not the one the stored secrets were written with.")),
    ((DatabaseTooNew, DatabaseTooOld, ForeignKeyViolation), N_("The database is not at the revision this Flowyard needs.")),
    (ConfigError, N_("Flowyard cannot start with this configuration.")),
)
ALL_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


@dataclass(frozen=True)
class Problem:
    """Why Flowyard cannot start, as translation keys and their values (see
    db.DatabaseUnavailable). retryable: it may go away by itself (PostgreSQL not reachable yet)."""

    key: str
    values: Mapping[str, str] = field(default_factory=dict)
    advice_key: str | None = None
    advice_values: Mapping[str, str] = field(default_factory=dict)
    retryable: bool = False

    def sentence(self, language: str) -> str:
        return i18n.translate_with(self.key, language, **self.values)

    def advice(self, language: str) -> str | None:
        if self.advice_key is None:
            return None
        return i18n.translate_with(self.advice_key, language, **self.advice_values)


def problem_for(error: BaseException) -> Problem:
    """The explanation of an error that stops Flowyard from starting: a DatabaseUnavailable keeps
    its own (its page sentence, without the database URL or PostgreSQL's names); the others get
    a sentence and their English message as the advice. Any other error has no explanation
    here: TypeError."""
    if isinstance(error, DatabaseUnavailable):
        return Problem(error.page_key, error.page_values, error.advice_key, error.advice_values, error.retryable)
    for kinds, key in EXPLANATIONS:
        if isinstance(error, kinds):
            return Problem(key, advice_key=ENGLISH_MESSAGE, advice_values={"message": str(error)})
    raise TypeError(f"no explanation for {type(error).__name__}")


def language_of(request: Request) -> str:
    """The language the browser asks for: before Flowyard runs there is no other to go by."""
    return i18n.best_language(request.headers.get("accept-language")) or i18n.FALLBACK_LANGUAGE


def _section(problem: Problem, language: str) -> dict[str, Any]:
    return {"language": language, "title": i18n.translate(TITLE, language),
            "sentence": problem.sentence(language), "advice": problem.advice(language),
            "after": i18n.translate(TRIES_AGAIN if problem.retryable else RESTART, language)}


class _SecurityHeaders:
    """The headers of web.SecurityMiddleware, on every answer (also the static files). Without
    HSTS: which proxies to believe is in the configuration, which may be what is broken."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers if scope["type"] == "http" else send)


def outage_app(problem: Problem) -> Starlette:
    """A server that answers every path with the page (503), in the browser's language. The
    page explains app.state.problem, which starts as `problem`."""

    async def explain(request: Request) -> Response:
        language, problem = language_of(request), request.app.state.problem
        sections = [_section(problem, language)]
        if language != i18n.SOURCE_LANGUAGE:
            sections.append(_section(problem, i18n.SOURCE_LANGUAGE))
        with i18n.language(language):  # base.html takes <html lang> from it
            # no-store: once Flowyard runs, the browser must not show this page from its cache.
            # A public page: always the dark theme, like every page before sign-in.
            return templates.TemplateResponse(request, "outage.html", {"sections": sections, "theme": DEFAULT_THEME},
                                              status_code=503, headers={"Cache-Control": "no-store"})

    async def healthz(_request: Request) -> Response:
        return JSONResponse({"status": "unavailable"}, status_code=503, headers={"Cache-Control": "no-store"})

    app = Starlette(routes=[Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static"),
                            Route("/healthz", healthz),
                            Route("/{path:path}", explain, methods=ALL_METHODS)],
                    middleware=[Middleware(_SecurityHeaders)])
    app.state.problem = problem
    return app
