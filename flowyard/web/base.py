# SPDX-License-Identifier: AGPL-3.0-or-later
"""What every page and API route shares: templates, the database session, the signed-in
user and their theme, who reads through an API key, error pages, the client's address and CSRF
tokens.

A route is for a signed-in session only (require_user, require_instance_admin), or it lets an API
key read too: require_principal(scope), on GET routes of the API only (R11; tests/_routes.py
checks both). A request with a key never reaches the session: SessionMiddleware does not read the
cookie then, and a route for sessions only refuses it with 403 {"error": "session_required"}."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.orm import Session
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import HTTPConnection

from .. import __version__, api_keys, applog, i18n, key_selection, maintenance, text_keys, web_sessions
from ..db import comes_back, database_error_text
from ..i18n_keys import N_
from ..models import API_SCOPES, ApiKey, User
from ..principals import KeyLimit, Viewer
from ..projects import FieldProblem, Invalid, NotFound, is_admin
from ..roles import Forbidden
from . import forms, navigation, project_colors

log = logging.getLogger("flowyard.web")

PACKAGE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"
STATIC_DIR = PACKAGE_DIR / "static"
# Static files need no session: they are answered without a database lookup and stay cacheable.
STATIC_PREFIX = "/static/"
SESSION_COOKIE = "flowyard_session"
BROWSER_SECRET = re.compile(r"[A-Za-z0-9_-]{32,64}")  # as secrets.token_urlsafe(32) makes it
# The theme of every page before sign-in, and of users who have not chosen one.
DEFAULT_THEME = "dark"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
i18n.register(templates.env)
# What base.html needs for the shell: the menu and the projects under it (read only by base.html,
# so the list fragment of the overview does without them), the role names and the version at the
# foot of the side panel, where the theme switch comes back to, and the letters in the account
# circle.
templates.env.globals.update(menu_for=navigation.menu_for, side_panel=navigation.side_panel,
                             projects_after=navigation.PROJECTS_AFTER,
                             all_projects_href=navigation.ALL_PROJECTS_HREF,
                             new_project_href=navigation.NEW_PROJECT_HREF, role_names=navigation.ROLE_NAMES,
                             flowyard_version=__version__, return_path=navigation.return_path)
templates.env.filters["initials"] = navigation.initials
templates.env.filters["seen"] = text_keys.seen  # what a run holds: a stranger may have written it
# The class that draws a project's colour (pc-<rrggbb>, from /project-colors.css).
templates.env.filters["color_class"] = project_colors.class_name
# What the form macros and the toast need: the problems of each field, a problem's text, the
# message of ?saved= and the slot of a name in a dialog's title (see forms.py).
templates.env.globals.update(problems_by_field=forms.problems_by_field, problem_text=forms.problem_text,
                             saved_message=forms.saved_message, saved_level=forms.saved_level, slot=forms.SLOT,
                             around=forms.around)

ERROR_CODES = {400: "bad_request", 401: "unauthenticated", 403: "forbidden", 404: "not_found",
               405: "method_not_allowed", 408: "timeout", 409: "conflict", 413: "too_large", 415: "unsupported_media_type",
               422: "invalid", 429: "too_many_requests", 500: "server_error", 503: "unavailable"}
ERROR_TITLES = {401: N_("Sign in required"), 403: N_("Access denied"), 404: N_("Page not found"),
                422: N_("The request could not be processed"), 503: N_("Back in a moment")}
SERVER_ERROR_TITLE = N_("Something went wrong")
# The one sentence under the title of an error page (a page can pass its own as `detail`).
ERROR_SENTENCES = {401: N_("This page is only for signed-in users."),
                   403: N_("This account may not open this page."),
                   404: N_("There is no page at this address."),
                   422: N_("The request sent values this page cannot use."),
                   500: N_("Flowyard ran into an unexpected error and wrote it to its log.")}
OTHER_ERROR_SENTENCE = N_("Flowyard could not complete this request.")


def error_sentence(status_code: int) -> str:
    """The translation key of the sentence an error page shows for `status_code`."""
    return ERROR_SENTENCES.get(status_code, OTHER_ERROR_SENTENCE)


templates.env.globals["error_sentence"] = error_sentence

_VERSIONS: dict[str, tuple[tuple[int, int], str]] = {}  # by a file: when it was written and its size, its hash


def version_of(path: str) -> str:
    """The version of a page's own file as it is on the disk now: the start of its content's SHA-256; "" for none. An
    update writes the new files while the old process still serves (audit of 24. 12.: a browser kept the new script under
    the old version's address for a year)."""
    file = Path(os.path.normpath(STATIC_DIR / path.removeprefix(STATIC_PREFIX)))  # /css/././app.css is /css/app.css
    try:
        written = (file.stat().st_mtime_ns, file.stat().st_size)
        known = _VERSIONS.get(str(file))
        if known is None or known[0] != written:
            known = _VERSIONS[str(file)] = written, hashlib.sha256(file.read_bytes()).hexdigest()[:12]
        return known[1]
    except OSError:
        return ""


def asset(path: str) -> str:
    """The address of a page's own file with its version (?v=…): the browser keeps it as long as it likes, and an update
    changes the address of what changed (the owner, 5. 12.: the old style sheets stayed after the Aurora's deploy; asking
    again each time made the pages' scripts come late)."""
    return f"{path}?v={version_of(path)}"


templates.env.globals["asset"] = asset


templates.env.globals["maintenance_state"] = maintenance.state  # the bar of every page while the database moves (48)


class LoginRequired(Exception):
    """The route needs a signed-in user (or a key) and there is none - also when the request's key
    is missing, unknown or disabled: one answer for all of them."""


class KeyRefused(Exception):
    """A request with an API key that the route does not let in: 403 with `body`."""

    def __init__(self, body: dict[str, str]) -> None:
        super().__init__(body["error"])
        self.body = body


# Methods a key may use: it only reads (R11). Anything else with a key is refused before its body
# is read (SessionMiddleware).
READ_METHODS = frozenset({"GET", "HEAD"})
SESSION_REQUIRED = {"error": "session_required"}
KEY_NOT_ALLOWED = {"error": "key_not_allowed"}
# What a route names that every valid key may read, whatever its scopes: only the description of the
# API (R10). Not a key's scope ("*" is that): no key is given it.
ANY_SCOPE = "any"


def is_api(request: Request) -> bool:
    return request.url.path.startswith("/api/")


def through_key(request: Request) -> bool:
    """Whether the request came with `Authorization: Bearer` (a key, valid or not) instead of a
    session."""
    return bool(getattr(request.state, "bearer", False))


def client_ip(request: HTTPConnection) -> str:
    return request.client.host if request.client else ""


def get_db(request: Request) -> Iterator[Session]:
    """The one session of the request; the page's side panel reads in it too (navigation.side_panel)."""
    with request.app.state.database.session() as session:
        request.state.db = session
        try:
            yield session
        finally:
            request.state.db = None


# How every route takes it (`db: Session = DB`). It ends with the route's function, before the answer goes out: with the
# scope of the request, FastAPI's default, a download somebody read slowly kept its connection of the pool, and an answer
# said "stored" before it was (audit of 24. 12. 2026).
DB = Depends(get_db, scope="function")


async def posted(request: Request) -> FormData:
    """The form as it was sent. It can only be read on the event loop; the route that takes it from here is a plain
    def, which runs on a thread: there the database, a vault or a provider that does not answer holds up nobody else
    (tests/conftest.py refuses a statement on the event loop)."""
    return await request.form()


def posted_texts(form: FormData = Depends(posted)) -> dict[str, str]:
    """The fields of the form as text, without its CSRF token."""
    return {key: str(value) for key, value in form.items() if key != "csrf_token"}


def current_user(request: Request, db: Session = DB) -> User | None:
    """The signed-in user, loaded in this request's database session (None if nobody). A request
    with a key is refused: what uses the session is for sessions only. Who asks was found when the
    head of the request came, and its body may come much later: an account turned off or a session
    ended meanwhile writes nothing any more (audit of 24. 12. 2026)."""
    if through_key(request):
        raise KeyRefused(SESSION_REQUIRED)
    user = db.get(User, request.state.viewer["id"]) if request.state.viewer else None
    if user is None or user.disabled:
        return None
    return user if request.method in READ_METHODS or web_sessions.goes_on(db, request.state.session_id) else None


def require_user(user: User | None = Depends(current_user)) -> User:
    if user is None:
        raise LoginRequired()
    return user


def require_instance_admin(user: User = Depends(require_user)) -> User:
    if not is_admin(user):
        raise StarletteHTTPException(403)
    return user


class PrincipalRequirement:
    """The dependency of require_principal(scope); tests/_routes.py recognises a route that takes a
    key by it."""

    def __init__(self, scope: str) -> None:
        if scope not in API_SCOPES and scope != ANY_SCOPE:
            raise ValueError(f"unknown scope {scope!r}: a route names one of models.API_SCOPES or ANY_SCOPE")
        self.scope = scope

    def __call__(self, request: Request, db: Session = DB) -> Viewer:
        if not through_key(request):
            user = current_user(request, db)
            if user is None:
                raise LoginRequired()
            return user
        if request.method not in READ_METHODS:
            raise KeyRefused(SESSION_REQUIRED)
        state = request.state
        if state.api_key_error == "key_not_allowed":
            raise KeyRefused(KEY_NOT_ALLOWED)
        if state.api_key_error is not None or state.principal is None:
            raise LoginRequired()
        if self.scope != ANY_SCOPE and not api_keys.grants(api_keys.scopes_of(state.api_key), self.scope):
            raise KeyRefused({"error": ERROR_CODES[403], "missing_scope": self.scope})
        if not isinstance(state.principal, User):
            return state.principal  # a service key
        # The key's owner, in this request's session; read at every request (R13). A key limited to
        # a selection reads within it: the limit goes on this User object of this session only, where
        # projects.visible_condition and projects.workflow_condition find it (principals.key_limit_of).
        owner = db.get(User, state.principal.id)
        if owner is None or owner.disabled:
            raise LoginRequired()
        key = db.get(ApiKey, state.api_key.id)
        owner.key_limit = key_selection.limit_of(db, key) if key is not None else KeyLimit(frozenset(), frozenset())
        return owner


def require_principal(scope: str) -> PrincipalRequirement:
    """A dependency of a GET route of the API that a key may read too: a signed-in user, or a key
    with `scope` (or "*"; ANY_SCOPE: any valid key), as the Viewer the domain reads for (a personal
    key: its owner; a service key: a ServiceKeyViewer). A key without the scope gets 403
    {"error": "forbidden", "missing_scope": scope}; one whose owner may not have keys any more 403
    {"error": "key_not_allowed"}; a missing, unknown or disabled key the 401 of no sign-in."""
    return PrincipalRequirement(scope)


def csrf_token(request: Request) -> str | None:
    """The CSRF token for forms of the signed-in session (None before sign-in; the sign-in
    pages use their own pre-session token)."""
    session_id = request.state.session_id
    return request.app.state.csrf.issue_for_session(session_id) if session_id else None


def effective_theme(choice: str | None) -> str:
    """The theme a user's choice (users.theme) gives: light only when chosen, else dark."""
    return "light" if choice == "light" else DEFAULT_THEME


def theme_of(request: Request) -> str:
    """The page's theme (<html data-theme>): light only for a signed-in user who chose it,
    otherwise dark. SessionMiddleware keeps the user's choice in the viewer, so it costs no
    query."""
    viewer = request.state.viewer
    return effective_theme(viewer.get("theme")) if viewer else DEFAULT_THEME


def render(request: Request, name: str, context: dict[str, Any] | None = None, status_code: int = 200) -> Response:
    values = {"viewer": request.state.viewer, "csrf_token": csrf_token(request), "theme": theme_of(request),
              **(context or {})}
    return templates.TemplateResponse(request, name, values, status_code=status_code)


class TooMany(StarletteHTTPException):
    """The request is one too many just now; `detail`: why, a translation key."""

    def __init__(self, detail: str) -> None:
        super().__init__(429, detail)


def error_response(request: Request, status_code: int, detail: str | None = None) -> Response:
    """The error as JSON {"error": code} for the API, else as the error page (`detail`: its own
    sentence, a translation key)."""
    if is_api(request):
        return JSONResponse({"error": ERROR_CODES.get(status_code, "error")}, status_code=status_code)
    return render(request, "error.html", {
        "status_code": status_code, "title": ERROR_TITLES.get(status_code, SERVER_ERROR_TITLE), "detail": detail}, status_code)


# A request that found no free connection to the database within the pool's wait (plan 56), or a database that is away
# for a moment: a clear answer, asked again in a moment, never the 500 page.
BUSY = N_("Flowyard is busy: every connection to the database is in use. Try again in a moment.")
AWAY = N_("Flowyard cannot reach its database right now. Try again in a moment.")
BUSY_RETRY_AFTER = "10"


def unhandled_response(request: Request, error: Exception) -> Response:
    """The answer to an error nothing caught: 503 while the database is busy or away (db.comes_back), else the 500 page;
    said in the log."""
    sparing, path = request.app.state.sparing, applog.shown_path(request.url.path)
    if not comes_back(error):
        if (more := sparing.more(type(error).__name__)) is not None:
            log.error("unhandled error on %s %s%s", request.method, path, more, exc_info=error)
        return error_response(request, 500)
    if (more := sparing.more("no database")) is not None:
        log.warning("no database for %s %s: %s%s", request.method, path, database_error_text(error), more)
    request.state.viewer = None  # the page without the side panel: it would ask the database again
    answer = (JSONResponse({"error": "busy"}, status_code=503) if is_api(request)
              else error_response(request, 503, BUSY if isinstance(error, PoolTimeout) else AWAY))
    answer.headers["Retry-After"] = BUSY_RETRY_AFTER
    return answer


def problem_json(problem: FieldProblem) -> dict[str, str | None]:
    """A problem of a refused change as the API shows it: its field (None: the change as a whole)
    and its message in the reader's language, the placeholders filled."""
    return {"field": problem.field, "message": i18n.translate_with(problem.message, None, **problem.values)}


VALUE_MISSING = N_("Fill this in.")
VALUE_WRONG = N_("This value does not fit here.")
BODY_NOT_JSON = N_("The body is not JSON.")
MAX_PROBLEMS = 20  # of a request of the wrong shape: a long list of wrong items answers briefly


def _field_of(location: Any) -> str | None:
    """The field of a validation error: its place without where it came from (body, query, path)."""
    parts = [str(part) for part in location]
    if parts and parts[0] in ("body", "query", "path", "header", "cookie"):
        parts = parts[1:]
    return ".".join(parts) or None


def _shape_problems(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The problems of a request of the wrong shape, in the reader's language: one per field, the
    first MAX_PROBLEMS of them. A body that is no JSON is the request as a whole (pydantic's place
    of it is the character where the JSON breaks)."""
    problems: list[dict[str, Any]] = []
    seen: set[str | None] = set()
    for error in errors:
        kind = error.get("type")
        field = None if kind == "json_invalid" else _field_of(error.get("loc", ()))
        if field in seen:
            continue
        seen.add(field)
        if kind == "json_invalid":
            message = BODY_NOT_JSON
        elif kind == "missing":
            message = VALUE_MISSING
        else:
            message = VALUE_WRONG
        problems.append({"field": field, "message": i18n.translate(message)})
        if len(problems) == MAX_PROBLEMS:
            break
    return problems


def _asked_for(request: Request) -> str:
    """The page a sign-in comes back to: the one asked for; for a form that was sent, the page it stood on (its own
    address only takes a form: sign-in led to "Something went wrong"; audit of 24. 12.)."""
    url: Any = request.url if request.method in READ_METHODS else urlsplit(request.headers.get("referer", ""))
    if url is not request.url and url.netloc != request.url.netloc:
        return "/"
    return safe_next(url.path + (f"?{url.query}" if url.query else ""))


def install_error_handlers(app: FastAPI) -> None:
    # The handlers that draw a page are plain functions, which Starlette runs in its thread pool:
    # the side panel of a signed-in user's error page reads the database (navigation.side_panel).
    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if not isinstance(exc, TooMany):
            return error_response(request, exc.status_code)
        if is_api(request):
            return JSONResponse({"error": ERROR_CODES[429], "problems": [problem_json(FieldProblem(None, exc.detail))]}, 429)
        return error_response(request, 429, exc.detail)

    @app.exception_handler(LoginRequired)
    async def login_required(request: Request, _exc: LoginRequired) -> Response:
        if is_api(request):
            # The same for no sign-in and for a missing, unknown or disabled key (R7).
            response = error_response(request, 401)
            response.headers["WWW-Authenticate"] = "Bearer"
            return response
        return RedirectResponse(f"/login?next={quote(_asked_for(request), safe='/')}", status_code=303)

    @app.exception_handler(KeyRefused)
    def key_refused(request: Request, exc: KeyRefused) -> Response:
        if is_api(request):
            return JSONResponse(exc.body, status_code=403)
        return error_response(request, 403)

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, exc: RequestValidationError) -> Response:
        # A body or parameter of the wrong shape: the API names each field, in the reader's
        # language, as for a refused change (left from the overview plan: pydantic's English).
        if is_api(request):
            return JSONResponse({"error": ERROR_CODES[422], "problems": _shape_problems(exc.errors())},
                                status_code=422)
        return error_response(request, 422)

    @app.exception_handler(NotFound)
    def not_found(request: Request, _exc: NotFound) -> Response:
        # What somebody may not see answers like what does not exist (also for the pages).
        return error_response(request, 404)

    @app.exception_handler(Forbidden)
    def forbidden(request: Request, exc: Forbidden) -> Response:
        # Something somebody sees, but may not do (R5): the page and the API say the refusal's own
        # sentence - why, and whom to ask.
        if is_api(request):
            return JSONResponse({"error": ERROR_CODES[403], "message": i18n.translate(exc.message)}, status_code=403)
        return error_response(request, 403, exc.message)

    @app.exception_handler(Invalid)
    def invalid_change(request: Request, exc: Invalid) -> Response:
        # A page shows the problems at its fields itself; one that does not gets the 422 page.
        if is_api(request):
            return JSONResponse({"error": ERROR_CODES[422], "problems": [problem_json(problem)
                                                                        for problem in exc.problems]},
                                status_code=422)
        return error_response(request, 422)

    app.add_exception_handler(Exception, unhandled_response)


# --- session cookie, CSRF and redirects shared by the sign-in and account pages --------------

CSRF_COOKIE = "flowyard_csrf"
# A form of a tab open since before another sign-in, or of a browser that keeps no cookies
NOT_FROM_THIS_PAGE = N_("This form did not come from this page. Reload the page and try again.")


def cookie_secure(request: Request) -> bool:
    """Secure cookies: as configured, otherwise whenever the request came over https (also
    through a trusted proxy, whose X-Forwarded-Proto has already been applied)."""
    configured = request.app.state.settings.cookie_secure
    return configured if configured is not None else request.url.scheme == "https"


def cookie_name(request: Any, name: str) -> str:
    """The session's or the form's cookie as this request names it: with __Host- over https, a name a browser takes
    only from this very host (never from another site of the domain: security audit of 12. 12., a planted session or
    form cookie), and only that name is read then; over http a browser refuses the prefix, so the plain name."""
    return f"__Host-{name}" if cookie_secure(request) else name


def browser_secret(request: Request, name: str) -> str:
    """The browser's secret in the cookie `name` of a form, to be set again; a new one when it has none of the shape Flowyard
    makes (what CodeQL found in 1.0.1: a line break in one was an error of the server)."""
    kept = request.cookies.get(name) or ""
    return kept if BROWSER_SECRET.fullmatch(kept) else secrets.token_urlsafe(32)


def set_session_cookie(request: Request, response: Response, token: str, *, max_age: timedelta) -> None:
    response.set_cookie(cookie_name(request, SESSION_COOKIE), token, max_age=int(max_age.total_seconds()),
                        httponly=True, samesite="lax", secure=cookie_secure(request), path="/")


def clear_session_cookie(request: Request, response: Response) -> None:
    response.delete_cookie(cookie_name(request, SESSION_COOKIE), path="/", httponly=True, samesite="lax",
                           secure=cookie_secure(request))


def render_anonymous_form(request: Request, name: str, context: dict[str, Any], status_code: int = 200, *,
                          may_be_stored: bool = False) -> Response:
    """Render a form shown before sign-in. Its CSRF token is bound to a random flowyard_csrf
    cookie, which is set here when the browser has none yet."""
    csrf_cookie = cookie_name(request, CSRF_COOKIE)
    value = request.cookies.get(csrf_cookie)
    new_cookie = not value
    if new_cookie:
        value = secrets.token_urlsafe(32)
    response = render(request, name, {**context, "csrf_token": request.app.state.csrf.issue_before_sign_in(value)},
                      status_code)
    if new_cookie:
        response.set_cookie(csrf_cookie, value, httponly=True, samesite="lax", secure=cookie_secure(request),
                            path="/")
    # never kept by the browser (audit of 5. 12., operations M4): the page of a password link holds its token.
    # A form somebody fills (may_be_stored) is left to the browser: Back gives the typed answers again.
    if not may_be_stored:
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def from_its_page(request: Request, csrf_token: Any) -> bool:
    """Whether a form shown before sign-in came from its page: its token is the one bound to the browser's
    flowyard_csrf cookie."""
    value = request.cookies.get(cookie_name(request, CSRF_COOKIE)) or ""
    return isinstance(csrf_token, str) and request.app.state.csrf.verify_before_sign_in(csrf_token, value)


def require_pre_session_csrf(request: Request, csrf_token: str = Form("")) -> None:
    """Dependency of the forms shown before sign-in (from_its_page)."""
    if not from_its_page(request, csrf_token):
        raise Forbidden(NOT_FROM_THIS_PAGE)


def require_csrf(request: Request, csrf_token: str = Form("")) -> None:
    """Dependency of every page form: with a session the token must be the session's. Without
    a session cookie the request carries no power, so it passes; a route that needs a user
    requires one on its own."""
    session_id = request.state.session_id
    if session_id is not None and not request.app.state.csrf.verify_session(csrf_token, session_id):
        raise Forbidden(NOT_FROM_THIS_PAGE)


def safe_next(target: str | None) -> str:
    """Only paths on this site: '/x' yes; '//host', 'https://host', '/\\host' no, nor any whitespace or control
    character (a browser drops a tab or a line break: '/\t/host' read '//host'; CodeQL review of 7./8. 12.)."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target \
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in target):
        return "/"
    return target
