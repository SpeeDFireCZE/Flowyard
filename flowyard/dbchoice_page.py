# SPDX-License-Identifier: AGPL-3.0-or-later
# The form adapted from Jellyscope's Settings → Database (same author).
"""The page *Choose the database* (spec 2026-11-30-flowyard-database-choice-and-docker-design.md; plan 27), served by
run.py on Flowyard's address while no database is chosen, as outage.py serves its page.

Before anybody signs in, whoever reaches the server may answer it, so it keeps the first owner's rules: it answers
only on an IP address, localhost or a name the admin configured (a name an attacker controls could otherwise
choose for them), a form needs the page's token (a field and a cookie) and an Origin that is the page's own (a page
elsewhere must not make an admin's browser choose), and the whole server tests or saves 10 times a minute at most (it
must not probe the network). A password typed is never written back into the form."""
from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import dbchoice, i18n
from .dbchoice import BAD_HOST, BAD_PORT, FILL_IN, MIXED  # noqa: F401 - the page's own words too
from .dbchoice import choice_of as _choice
from .dbchoice import typed_of as _typed
from .db import CHECK_THE_SERVER
from .i18n_keys import N_
from .outage import ALL_METHODS
from .web import FOREIGN_ORIGIN_DETAIL, SecurityMiddleware, _claimed_origin, _origin
from .web.base import DEFAULT_THEME, STATIC_DIR, templates
from .web.body_limit import BodyLimitMiddleware
from .web.login import SETUP_HOST_DETAIL, SETUP_HOST_TITLE, TOO_MANY_ATTEMPTS, _setup_host_allowed

TITLE = N_("Choose the database")
WORKS = N_("Flowyard can use this database.")
AGAIN = N_("Type the password again, then Save.")  # it never comes back into the page (review I5)
STARTING = N_("Flowyard starts with {database}. The setup of the first account opens in a few seconds; if it does "
              "not, reload this page.")
ANOTHER = N_("Another choice was saved first: {database}. Flowyard starts with it; if it does not open in a few "
             "seconds, reload this page.")
CANNOT_WRITE = N_("Flowyard cannot write to its data folder {folder}.")
GIVE_IT = N_("Give it to the user Flowyard runs as, for example: sudo chown -R {uid}:{gid} {folder}")
REFUSED = N_("This form did not come from this page. Reload the page and try again.")
# What the console says of a server that does not answer names the variable; here the form chooses instead.
CHECK_HERE = N_("Check that the database server runs at that address and that its user and database exist.")
COOKIE = "flowyard_choice"
PER_MINUTE = 10


class _Rate:
    """At most PER_MINUTE tests or saves a minute for the whole server."""

    def __init__(self) -> None:
        self.times: deque[float] = deque()
        self.lock = threading.Lock()

    def allowed(self) -> bool:
        now = time.monotonic()
        with self.lock:
            while self.times and now - self.times[0] >= 60:
                self.times.popleft()
            if len(self.times) >= PER_MINUTE:
                return False
            self.times.append(now)
            return True


def _language(request: Request) -> str:
    return i18n.best_language(request.headers.get("accept-language")) or i18n.FALLBACK_LANGUAGE


def _own_origin(request: Request) -> Any:
    host = request.headers.get("host") or (f"{request.url.hostname}:{request.url.port}" if request.url.port else "")
    return _origin(request.url.scheme, host) if host else None


def choice_app(settings: Any, on_chosen: Callable[[dict[str, Any]], None]) -> Starlette:
    """Every path answers the form; POST /choose-database tests (action=test) or saves (action=save) a choice. A
    saved one is handed to `on_chosen` once, and from then on every path says that Flowyard starts (run.py makes
    the database ready meanwhile, so the address never closes in between; review M12)."""
    token = secrets.token_urlsafe(32)
    rate = _Rate()
    saving = threading.Lock()
    done: list[dict[str, Any]] = []
    public = _claimed_origin(settings.public_origin) if settings.public_origin else None

    def render(request: Request, *, typed: dict[str, str] | None = None, said: str | None = None,
               advice: str | None = None, works: bool = False, again: bool = False, starting: bool = False,
               status_code: int = 200, values: dict[str, Any] | None = None) -> Response:
        language = _language(request)
        with i18n.language(language):
            answer = templates.TemplateResponse(request, "choose_database.html", {
                "theme": DEFAULT_THEME, "token": token, "typed": typed or {"kind": "sqlite", "port": "5432",
                                                                          "database": "flowyard", "user": "flowyard"},
                "said": i18n.translate_with(said, language, **(values or {})) if said else None,
                "advice": advice, "works": works, "again": again, "starting": starting}, status_code=status_code,
                headers={"Cache-Control": "no-store"})
        answer.set_cookie(COOKIE, token, httponly=True, samesite="strict", path="/")
        return answer

    def refused(request: Request, key: str, status_code: int, detail: str | None = None) -> Response:
        with i18n.language(_language(request)):
            return templates.TemplateResponse(request, "error.html", {  # error.html translates the keys itself
                "theme": DEFAULT_THEME, "status_code": status_code, "title": key, "detail": detail},
                status_code=status_code)

    def started(request: Request, said: str = STARTING) -> Response:
        return render(request, said=said, starting=True, values={"database": dbchoice.described(done[0],
                                                                                                settings.data_dir)})

    async def ask(request: Request) -> Response:
        if not _setup_host_allowed(request):
            return refused(request, SETUP_HOST_TITLE, 400, SETUP_HOST_DETAIL)
        posted = request.method == "POST" and request.url.path == "/choose-database"
        if done and not posted:
            return started(request)
        if not posted:
            return render(request)
        origin = request.headers.get("origin")
        if origin is not None and _claimed_origin(origin) not in (_own_origin(request), public):  # behind a proxy too
            return refused(request, REFUSED, 403, FOREIGN_ORIGIN_DETAIL)
        form = await request.form()
        # bytes: compare_digest refuses text that is not ASCII (review M9)
        if not (hmac.compare_digest(str(form.get("token") or "").encode(), token.encode())
                and hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), token.encode())):
            return refused(request, REFUSED, 403)
        typed, password = _typed(form), str(form.get("password") or "")
        if done:  # another browser saved first: say which, never a second start (review M13)
            return started(request, STARTING if _choice(typed, password, settings.data_dir)[0] == done[0] else ANOTHER)
        if not rate.allowed():  # before any look at the disk (security review of 1.1.2, M5)
            return refused(request, TOO_MANY_ATTEMPTS, 429)
        choice, wrong = _choice(typed, password, settings.data_dir)
        if choice is None:
            return render(request, typed=typed, said=wrong, status_code=422)
        language = _language(request)
        problem = await run_in_threadpool(dbchoice.check, dbchoice.url_of(choice, settings.data_dir))  # may wait
        if problem is not None:
            advice = CHECK_HERE if problem.advice_key == CHECK_THE_SERVER else problem.advice_key
            return render(request, typed=typed, said=problem.key, values=problem.values,
                          advice=i18n.translate_with(advice, language, **problem.advice_values) if advice else None)
        if form.get("action") != "save":
            return render(request, typed=typed, said=WORKS, works=True, again=choice["kind"] == "postgresql")
        with saving:
            if done:
                return started(request, STARTING if choice == done[0] else ANOTHER)
            try:
                if choice.get("path"):  # the file made first: a chosen file missing stops the start (review I3)
                    settings.data_dir.mkdir(parents=True, exist_ok=True)
                    dbchoice.sqlite_path(choice, settings.data_dir).touch(exist_ok=True)
                dbchoice.save(settings.data_dir, choice)
            except OSError:
                return render(request, typed=typed, said=CANNOT_WRITE, values={"folder": settings.data_dir},
                              advice=i18n.translate_with(GIVE_IT, language, uid=os.getuid(), gid=os.getgid(),
                                                         folder=settings.data_dir))
            done.append(choice)
        on_chosen(choice)
        return started(request)

    async def healthz(_request: Request) -> Response:
        return JSONResponse({"status": "starting" if done else "choose_database"}, headers={"Cache-Control": "no-store"})

    app = Starlette(routes=[Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static"),
                            Route("/healthz", healthz),
                            Route("/{path:path}", ask, methods=ALL_METHODS)],
                    # the proxy's scheme and host believed as the app does; the app's body limit (review C1, M11)
                    middleware=[Middleware(SecurityMiddleware, settings=settings), Middleware(BodyLimitMiddleware)])
    app.state.settings = settings
    return app
