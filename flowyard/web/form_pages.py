# SPDX-License-Identifier: AGPL-3.0-or-later
"""A form's pages (spec 2026-11-30-flowyard-web-forms-design.md; plan 29): /form/<path> (the production version,
while production is on), /form-uat/<path> (UAT, while UAT is on) and /form-test/<path> (the editor's content, while
somebody listens; one send). GET shows the form; POST checks the send field by field (a refused one shows the form
again with what was typed and the problems), runs it once with its values and files, keeps the send for this
browser and goes at once to its waiting page. The body is read as a webhook's, within its caps; the form's token is
the forms before sign-in's (a token in the page bound to the browser's cookie). The pages have the public look,
signed in or not."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from urllib.parse import urlsplit

from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool
from starlette.formparsers import MultiPartException

from .. import instance_settings, nodes, roles, workflows
import threading

from ..login_throttle import RateLimiter, _keys
from ..models import User
from ..projects import NotFound
from ..roles import Forbidden
from ..secret_box import SecretBoxError
from ..files import FileTooLarge, RunFilesFull
from ..i18n_keys import N_
from ..models import Execution, WebhookPath, Workflow
from ..runs import form_checks, form_logins, form_sends, webhook_tests
from ..runs.start import QueueFull, WorkflowGone
from . import webhooks
from .base import CSRF_COOKIE, client_ip, cookie_name, cookie_secure, render_anonymous_form, through_key
from .forms import Problem

router = APIRouter()

PREFIXES = {"production": "/form", "uat": "/form-uat", "test": "/form-test"}
SEND_COOKIE = "flowyard_form_send"  # the browser's secret: only it opens the waiting pages of its sends
SEND_SECRET = re.compile(r"[A-Za-z0-9_-]{32,64}")  # as secrets.token_urlsafe(32) makes it
TOO_BIG = N_("The form is too big.")
TOO_MANY = N_("Too many sends at once, try again in a while.")
NOT_THERE = N_("There is no such form here.")
NOT_A_FORM = N_("This is no form's send.")
NOT_YOURS = N_("You may not use this form.")
WRONG_LOGIN = N_("The name or password is not right.")
TOO_MANY_TRIES = N_("Too many tries. Try again in a minute.")
LOGIN_HOURS = 12
_tries = RateLimiter(limit=10, window_seconds=60)  # wrong names and passwords from one client a minute
_tries_lock = threading.Lock()  # a try is checked and counted at once (review of plan 29, 3)


def forget_tries() -> None:
    """For the tests: the counting starts again."""
    global _tries
    _tries = RateLimiter(limit=10, window_seconds=60)
SENT_MARK = "/sent/"  # <path>/sent/<id>: a send's waiting page; <path>/sent/<id>/state: its state as JSON


def _path(value: str) -> str:
    return value.strip().strip("/").lower()


def _find(database: Any, environment: str, path: str) -> dict[str, Any] | None:
    """The form's workflow, version and step at the address; None when it answers nothing."""
    with database.session() as db:
        caps = {"file_max": instance_settings.file_max_bytes(db), "files_max": instance_settings.run_files_max_bytes(db)}
        if environment == "test":
            row = webhook_tests.listening(db, path, "form")
            hook = next((node for node in row.definition.get("nodes", [])
                         if node.get("id") == row.node_id), None) if row else None
            if hook is None:
                return None
            return {"workflow_id": row.workflow_id, "hook": hook, "definition": row.definition,
                    "number": row.version_number, "node_id": row.node_id, "test": row.id, "path": path,
                    "method": "POST", "kind": "form", "stop_at": row.stop_at, "stop_before": row.stop_before,
                    "saved_by": row.user_id, **caps}
        held = db.scalar(select(WebhookPath).where(WebhookPath.environment == environment, WebhookPath.kind == "form",
                                                   WebhookPath.path == path))
        workflow = db.get(Workflow, held.workflow_id) if held else None
        if workflow is None or workflow.deleted_at is not None:
            return None
        on, version = (workflow.production_active, workflow.production_version) if environment == "production" \
            else (workflow.uat_active, workflow.uat_version)
        if not on or version is None:
            return None
        hook = next((node for node in version.definition.get("nodes", [])
                     if node.get("id") == held.node_id and node.get("type") == "formTrigger"), None)
        if hook is None:
            return None
        return {"workflow_id": workflow.id, "hook": hook, "definition": version.definition, "number": version.number,
                "node_id": held.node_id, "path": path, "saved_by": version.saved_by, **caps}


def _params(found: dict[str, Any]) -> dict[str, Any]:
    return nodes.REGISTRY["formTrigger"].merged_params(found["hook"].get("params"))


def pages_of(fields: list[dict[str, Any]], problems: dict[str, str] | None) -> tuple[list[dict[str, Any]], int | None]:
    """A form's pages (plan 44: a field of the kind page starts one; no empty first page) and the page of its first
    problem; shared with the form a run waits for (plan 49)."""
    pages: list[dict[str, Any]] = [{"title": "", "fields": []}]
    for field in fields:
        if field.get("kind") == "page":
            pages.append({"title": field.get("label") or "", "fields": []})
        else:
            pages[-1]["fields"].append({**field, "pairs": [(option, option) for option in field.get("options") or []]})
    pages = [part for index, part in enumerate(pages) if part["fields"] or index > 0]
    first = next((index for index, part in enumerate(pages)
                  if any(one["name"] in (problems or {}) for one in part["fields"])), None)
    return pages, first


def form_page(request: Request, found: dict[str, Any], environment: str, *, typed: dict[str, Any] | None = None,
              problems: dict[str, str] | None = None, said: str | None = None, status_code: int = 200) -> Response:
    """The form (`typed`: what a refused send had, files left out; `problems` by field; `said`: of the whole)."""
    params = _params(found)
    shown = [Problem(message, field=f"form-{name}") for name, message in (problems or {}).items()]  # the fields' keys
    if said:
        shown.insert(0, Problem(said))
    pages, first = pages_of(params.get("fields") or [], problems)
    captcha = params.get("captcha") or "none"
    checked = {"kind": captcha, "site_key": params.get("turnstile_site_key") or "",
               "script": form_checks.TURNSTILE_SCRIPT}
    if captcha == "check":
        checked.update(form_checks.challenge(request.app.state.settings.secret_key, f"{environment}:{found['path']}"))
    answer = render_anonymous_form(request, "form.html", {
        "viewer": None,  # the form's own look, signed in or not
        "form": params, "typed": typed or {}, "problems": shown,
        "pages": pages, "first_problem_page": first, "captcha": checked,
        "action": _address(environment, found)}, status_code, may_be_stored=True)
    if captcha == "turnstile":  # its widget comes from Cloudflare (plan 44): only this page lets it in
        answer.headers["Content-Security-Policy"] = TURNSTILE_POLICY
    return answer


CHECK_FIELDS = ("pow_challenge", "pow_signature", "pow_nonce", "cf-turnstile-response")
TURNSTILE_POLICY = (f"default-src 'self'; object-src 'none'; script-src 'self' {form_checks.TURNSTILE_HOST}; "
                    f"frame-src {form_checks.TURNSTILE_HOST}; connect-src 'self' {form_checks.TURNSTILE_HOST}; "
                    "style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")


def _one(data: dict[str, Any], name: str) -> Any:
    value = data.get(name)
    return value[-1] if isinstance(value, list) and value else value


def _a_person(request: Request, found: dict[str, Any], environment: str, data: dict[str, Any]) -> bool:
    """Whether the send passed the form's check (plan 44): none, the browser's proof of work, or Turnstile (its
    secret key read with the rights of who saved the version, or started the test listener)."""
    params = _params(found)
    kind = params.get("captcha") or "none"
    if kind == "check":
        return form_checks.solved(request.app.state.settings.secret_key, _one(data, "pow_challenge"),
                                  _one(data, "pow_signature"), _one(data, "pow_nonce"), f"{environment}:{found['path']}")
    if kind != "turnstile":
        return True
    chosen = (found["hook"].get("credentials") or {}).get("turnstile")
    values = webhooks._saved_by_values(request, found, environment, chosen) if chosen is not None else None
    if values is None:
        return False
    return form_checks.turnstile_ok(str(values.get("secret") or ""), _one(data, "cf-turnstile-response"),
                                    client_ip(request))


def _has_content(readable: Any) -> bool:
    readable.seek(0, 2)
    size = readable.tell()
    readable.seek(0)
    return size > 0


def _gone(request: Request, status_code: int = 404, said: str = NOT_THERE) -> Response:
    return render_anonymous_form(request, "form_gone.html", {"viewer": None, "said": said}, status_code)


def _state(db: Any, execution_id: int | None) -> tuple[str, dict[str, Any] | None]:
    """working | ending (with Form ending's answer) | sent | failed: what the run of a send is at."""
    run = db.get(Execution, execution_id) if execution_id is not None else None
    if run is None:  # only a finished run is deleted (the upkeep, by hand): done (review of plan 29, 4)
        return "sent", None
    answer = run.response.get("form") if isinstance(run.response, dict) else None
    if isinstance(answer, dict):
        return "ending", answer
    if run.status in ("success", "waiting"):  # waiting for an approval (plan 35): the send was taken
        return "sent", None
    return ("failed", None) if run.status in ("error", "canceled") else ("working", None)


def _allowed_address(url: Any) -> bool:
    """Form ending's redirect: http or https with a host only (never javascript:, data: or //elsewhere)."""
    parts = urlsplit(url) if isinstance(url, str) else None
    return parts is not None and parts.scheme in ("http", "https") and bool(parts.netloc) \
        and not any(char in url for char in "\r\n\t")


def _sent_page(request: Request, environment: str, rest: str) -> Response:
    """A send's waiting page (and its state as JSON), for the browser that sent it, while it is kept."""
    path, _mark, tail = rest.rpartition(SENT_MARK)
    send_id, _slash, what = tail.partition("/")
    with request.app.state.database.session() as db:
        send = form_sends.find(db, send_id, request.cookies.get(SEND_COOKIE))
        if send is None or send.environment != environment or send.path != _path(path) or what not in ("", "state"):
            return JSONResponse({"error": "not_found"}, status_code=404) if what == "state" else _gone(request)
        found, answer = _state(db, send.execution_id)
    if what == "state":
        return _not_kept(JSONResponse({"state": found}))
    again = f"{PREFIXES[environment]}/{send.path}"
    if found == "ending" and answer.get("mode") == "redirect":
        # a page that goes on, never a 303 elsewhere: right after a send the redirect is still the form's
        # submission, which the page's form-action 'self' blocks (review of plan 29, 1)
        found = "away" if _allowed_address(answer.get("url")) else "refused"
        answer = answer if found == "away" else None
    return _not_kept(render_anonymous_form(request, "form_sent.html", {
        "viewer": None, "state": found, "answer": answer or {}, "again": again}, 200))


def _not_kept(response: Response) -> Response:
    """A send's pages show the run's data: a shared computer's Back or history keeps none (review of plan 29, 8)."""
    response.headers["Cache-Control"] = "no-store"
    return response


# --- who may fill it in (Task 4) ------------------------------------------------------------------------------

def _address(environment: str, found: dict[str, Any]) -> str:
    return f"{PREFIXES[environment]}/{found['path']}"


def _cookie_name(found: dict[str, Any]) -> str:
    """One cookie a form step (its three addresses share it): another form's never lets in."""
    return "flowyard_form_login_" + hashlib.sha256(f"{found['workflow_id']}:{found['node_id']}".encode()).hexdigest()[:16]


def _login_cookie(request: Request, found: dict[str, Any], updated_at: str) -> str:
    """The form's pass, encrypted with the instance's key: its step, its login's time (a new password ends it) and
    its end."""
    return request.app.state.secret_box.encrypt(json.dumps({
        "w": found["workflow_id"], "n": found["node_id"], "u": updated_at, "e": time.time() + LOGIN_HOURS * 3600}))


def _let_in(request: Request, found: dict[str, Any]) -> bool:
    value = request.cookies.get(_cookie_name(found))
    if not value:
        return False
    try:
        held = json.loads(request.app.state.secret_box.decrypt(value))
    except (SecretBoxError, ValueError):
        return False
    with request.app.state.database.session() as db:
        row = form_logins.login(db, found["workflow_id"], found["node_id"])
    return isinstance(held, dict) and row is not None and held.get("w") == found["workflow_id"] \
        and held.get("n") == found["node_id"] and held.get("u") == row.updated_at.isoformat() \
        and isinstance(held.get("e"), (int, float)) and held["e"] > time.time()


def _person(request: Request, found: dict[str, Any]) -> User | Response:
    """Flowyard's user who may run the workflow (runner and up), checked at each page and each send; else where to
    go: sign-in and back, or 403."""
    viewer = request.state.viewer
    if viewer is None or through_key(request):
        return RedirectResponse("/login?next=" + quote(request.url.path, safe=""), status_code=303)
    with request.app.state.database.session() as db:
        user = db.get(User, viewer["id"])
        try:
            if user is None or user.disabled:
                raise Forbidden(NOT_YOURS)
            roles.require_workflow(db, user, workflows.get_visible(db, user, found["workflow_id"]), "runner")
        except (Forbidden, NotFound):
            return _gone(request, 403, NOT_YOURS)
        db.expunge(user)
    return user


def _sign_in_page(request: Request, found: dict[str, Any], environment: str, said: str | None = None,
                  status_code: int = 401) -> Response:
    params = _params(found)
    return render_anonymous_form(request, "form_sign_in.html", {
        "viewer": None, "form": params, "action": _address(environment, found),
        "problems": [Problem(said)] if said else []}, status_code)


def _guard(request: Request, found: dict[str, Any], environment: str) -> Response | User | None:
    """None or the person when the form may be filled in here; else the answer (sign-in, its page, 403)."""
    auth = _params(found).get("auth") or "none"
    if auth == "password":
        return None if _let_in(request, found) else _sign_in_page(request, found, environment)
    if auth == "users":
        return _person(request, found)
    return None


def _sign_in(request: Request, found: dict[str, Any], environment: str, data: dict[str, Any]) -> Response:
    """The form's own sign-in: right → its cookie and the form; 10 wrong tries a minute from one address → 429."""
    client = _keys(client_ip(request))[0]  # an IPv6 /64 is one client, as the sign-in's limits count it
    with _tries_lock:
        if _tries.blocked(client):
            return _sign_in_page(request, found, environment, TOO_MANY_TRIES, 429)
        _tries.hit(client)  # counted before the check: tries at once cannot pass the limit
    with request.app.state.database.session() as db:
        row = form_logins.matches(db, found["workflow_id"], found["node_id"], str(data.get("username") or ""),
                                  str(data.get("password") or ""))
        updated_at = row.updated_at.isoformat() if row is not None else None
    if updated_at is None:
        return _sign_in_page(request, found, environment, WRONG_LOGIN)
    _tries.unhit(client)  # a right one takes its count back
    response = RedirectResponse(_address(environment, found), status_code=303)
    response.set_cookie(_cookie_name(found), _login_cookie(request, found, updated_at), max_age=LOGIN_HOURS * 3600,
                        httponly=True, samesite="lax", secure=cookie_secure(request))
    return response


async def _show(request: Request, environment: str, path: str) -> Response:
    if SENT_MARK in path:
        return await run_in_threadpool(_sent_page, request, environment, path)
    found = await run_in_threadpool(_find, request.app.state.database, environment, _path(path))
    if found is None:
        return _gone(request)
    guarded = await run_in_threadpool(_guard, request, found, environment)
    if isinstance(guarded, Response):
        return guarded
    return form_page(request, found, environment)


async def _send(request: Request, environment: str, path: str) -> Response:
    found = await run_in_threadpool(_find, request.app.state.database, environment, _path(path))
    if found is None:
        return _gone(request)
    kind = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if kind not in ("multipart/form-data", "application/x-www-form-urlencoded"):  # a form's body only (review, 6)
        return _gone(request, 415, NOT_A_FORM)
    try:
        data, files = await webhooks._body(request, found)
    except webhooks._TooLarge:
        return form_page(request, found, environment, said=TOO_BIG, status_code=413)
    except (MultiPartException, ValueError, RecursionError):
        return _gone(request, 400, TOO_BIG)
    try:
        token = data.get("csrf_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not request.app.state.csrf.verify_before_sign_in(
                token, request.cookies.get(cookie_name(request, CSRF_COOKIE)) or ""):
            return _gone(request, 403, N_("The form was not sent from its page. Open it again and send it."))
        if data.get("form_step") == "sign_in" and (_params(found).get("auth") or "none") == "password":
            return await run_in_threadpool(_sign_in, request, found, environment, data)
        guarded = await run_in_threadpool(_guard, request, found, environment)  # again at the send (Focus 5)
        if isinstance(guarded, Response):
            return guarded
        typed = {name: value for name, value in data.items() if name not in ("csrf_token", *CHECK_FIELDS)}
        if not await run_in_threadpool(_a_person, request, found, environment, data):  # the form's check (plan 44)
            return form_page(request, found, environment, typed=typed, said=form_checks.NOT_A_PERSON,
                             status_code=422)
        fields = _params(found).get("fields") or []
        wanted = {field["name"] for field in fields if field["kind"] == "file"}
        sent = [one for one in files if one[0] in wanted and _has_content(one[3])]  # an empty input sends no file
        values, problems = form_sends.values_of(fields, data, {one[0] for one in sent})
        if isinstance(guarded, User):  # Flowyard's users: the run is theirs and says who sent it
            values["submitted_by"] = {"id": guarded.id, "name": guarded.name, "email": guarded.email}
            found = {**found, "triggered_by": guarded.id}
        if problems:
            return form_page(request, found, environment, typed=typed, problems=problems, status_code=422)
        try:
            execution_id = await run_in_threadpool(webhooks._queue, request, found, environment, {"json": values}, sent)
        except WorkflowGone:
            return _gone(request)
        except QueueFull:
            return form_page(request, found, environment, typed=typed, said=TOO_MANY, status_code=429)
        except (FileTooLarge, RunFilesFull):
            return form_page(request, found, environment, typed=typed, said=TOO_BIG, status_code=413)
    finally:
        for *_, readable in files:
            readable.close()
    request.app.state.workers.wake()
    # the browser's own secret again, only of the shape Flowyard makes (CodeQL review of 7./8. 12.)
    kept = request.cookies.get(SEND_COOKIE) or ""
    secret = kept if SEND_SECRET.fullmatch(kept) else secrets.token_urlsafe(32)
    with request.app.state.database.session() as db:
        send_id = form_sends.make(db, workflow_id=found["workflow_id"], node_id=found["node_id"],
                                  environment=environment, path=found["path"], execution_id=execution_id,
                                  browser_secret=secret)
    response = RedirectResponse(f"{_address(environment, found)}/sent/{send_id}", status_code=303)
    response.set_cookie(SEND_COOKIE, secret, max_age=int(form_sends.KEEP.total_seconds()), httponly=True,
                        samesite="lax", secure=cookie_secure(request))
    return response


@router.get("/form/{path:path}", include_in_schema=False)
async def production_form(request: Request, path: str) -> Response:
    return await _show(request, "production", path)


@router.post("/form/{path:path}", include_in_schema=False)
async def production_send(request: Request, path: str) -> Response:
    return await _send(request, "production", path)


@router.get("/form-uat/{path:path}", include_in_schema=False)
async def uat_form(request: Request, path: str) -> Response:
    return await _show(request, "uat", path)


@router.post("/form-uat/{path:path}", include_in_schema=False)
async def uat_send(request: Request, path: str) -> Response:
    return await _send(request, "uat", path)


@router.get("/form-test/{path:path}", include_in_schema=False)
async def test_form(request: Request, path: str) -> Response:
    return await _show(request, "test", path)


@router.post("/form-test/{path:path}", include_in_schema=False)
async def test_send(request: Request, path: str) -> Response:
    return await _send(request, "test", path)
