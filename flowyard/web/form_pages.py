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
import logging
import re
import secrets
import time
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from .. import maintenance, nodes, workflows
from ..files import FileTooLarge, RunFilesFull
from ..i18n_keys import N_
from ..models import Execution, User
from ..projects import NotFound
from ..roles import Forbidden
from ..runs import form_checks, form_logins, form_sends
from ..runs.start import QueueFull, WorkflowGone
from ..secret_box import SecretBoxError
from . import call_bodies, outside
from .base import client_ip, cookie_secure, from_its_page, render_anonymous_form, through_key
from .forms import Problem

log = logging.getLogger(__name__)
router = APIRouter()

PREFIXES = {"production": "/form", "uat": "/form-uat", "test": "/form-test"}
SEND_COOKIE = "flowyard_form_send"  # the browser's secret: only it opens the waiting pages of its sends
SEND_SECRET = re.compile(r"[A-Za-z0-9_-]{32,64}")  # as secrets.token_urlsafe(32) makes it
PAGE_FIELD = "form_page"  # the page's own id: what is sent twice from one page is one send
TOO_BIG = N_("The form is too big.")
TOO_MANY = N_("Too many sends at once, try again in a while.")
NOT_THERE = N_("There is no such form here.")
NOT_A_FORM = N_("This is no form's send.")
NOT_YOURS = N_("You may not use this form.")
NOT_FROM_PAGE = N_("The form was not sent from its page. Open it again and send it.")
NOT_NOW = N_("The form cannot be sent right now. Try again in a while.")
CHANGED = N_("The form changed while you filled it in. Look it over and send it again.")
WRONG_LOGIN = N_("The name or password is not right.")
TOO_MANY_TRIES = N_("Too many tries. Try again in a minute.")
LOGIN_HOURS = 12
SENT_MARK = "/sent/"  # <path>/sent/<id>: a send's waiting page
FILE_AGAIN = N_("Choose the file again: a page cannot keep it.")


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


def render_form(request: Request, form: dict[str, Any], action: str, *, file_max: int, captcha: dict[str, Any] | None = None,
                typed: dict[str, Any] | None = None, problems: dict[str, str] | None = None, said: str | None = None,
                files: Iterable[str] = (), knows_sender: bool = False, status_code: int = 200) -> Response:
    """A form in the public look, signed in or not (`typed`: what a refused send had; `files`: the fields whose file it
    had, which is to be chosen again; `problems` by field; `said`: of the whole; `knows_sender`: the run gets who sends
    it, and the form says so); shared with the form a run waits for (plan 49)."""
    problems = {**{name: FILE_AGAIN for name in files}, **(problems or {})}
    shown = [Problem(message, field=f"form-{name}") for name, message in problems.items()]  # the fields' keys
    if said:
        shown.insert(0, Problem(said))
    pages, first = pages_of(form.get("fields") or [], problems)
    return render_anonymous_form(request, "form.html", {
        "viewer": None, "form": form, "action": action, "pages": pages, "first_problem_page": first, "problems": shown,
        "typed": {name: _one(typed, name) or "" for name in typed or {}}, "captcha": captcha or {"kind": "none"},
        "page_id": secrets.token_urlsafe(16), "file_max": file_max, "knows_sender": knows_sender}, status_code,
        may_be_stored=True)


def form_page(request: Request, found: dict[str, Any], **shown: Any) -> Response:
    """The form at the address, as render_form shows it."""
    params = _params(found)
    captcha = {"kind": params.get("captcha") or "none", "site_key": params.get("turnstile_site_key") or "",
               "script": form_checks.TURNSTILE_SCRIPT}
    if captcha["kind"] == "check":
        captcha.update(form_checks.challenge(request.app.state.settings.secret_key, _place(found)))
    answer = render_form(request, params, _address(found), file_max=found["file_max"], captcha=captcha,
                         knows_sender=params.get("auth") == "users", **shown)
    _keep_secret(request, answer, _browser_secret(request))  # so that two sends of the page know each other
    if captcha["kind"] == "turnstile":  # its widget comes from Cloudflare (plan 44): only this page lets it in
        answer.headers["Content-Security-Policy"] = TURNSTILE_POLICY
    return answer


TURNSTILE_POLICY = (f"default-src 'self'; object-src 'none'; script-src 'self' {form_checks.TURNSTILE_HOST}; "
                    f"frame-src {form_checks.TURNSTILE_HOST}; connect-src 'self' {form_checks.TURNSTILE_HOST}; "
                    "style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")


def _one(data: dict[str, Any], name: str) -> Any:
    value = data.get(name)
    return value[-1] if isinstance(value, list) and value else value


def _place(found: dict[str, Any]) -> str:
    """What a browser's check is made for: this form's this address."""
    return f"{found['environment']}:{found['path']}"


def _a_person(request: Request, found: dict[str, Any], data: dict[str, Any]) -> bool:
    """Whether the send passed the form's check (plan 44): none, the browser's proof of work, or Turnstile (its
    secret key read with the rights of who saved the version, or started the test listener)."""
    kind = _params(found).get("captcha") or "none"
    if kind == "check":
        return form_checks.solved(request.app.state.settings.secret_key, _one(data, "pow_challenge"),
                                  _one(data, "pow_signature"), _one(data, "pow_nonce"), _place(found))
    if kind != "turnstile":
        return True
    values = outside.credential_values(request, found, (found["hook"].get("credentials") or {}).get("turnstile"))
    return form_checks.turnstile_ok(str(values.get("secret") or ""), _one(data, "cf-turnstile-response"),
                                    client_ip(request))


def file_size(readable: Any) -> int:
    """How many bytes the file sent has; read from its start again after."""
    size = readable.seek(0, 2)
    readable.seek(0)
    return size


def _gone(request: Request, status_code: int = 404, said: str = NOT_THERE, form_of: str | None = None) -> Response:
    return say(request, N_("Form"), said, status_code, form_of)


def say(request: Request, heading: str, said: str, status_code: int = 200, form_of: str | None = None,
        **values: Any) -> Response:
    """A page of the public look that only says something (`said` filled with `values`) under a heading. `form_of`: it comes
    after a send of the form at this address."""
    return render_anonymous_form(request, "said.html", {"viewer": None, "heading": heading, "said": said, "values": values,
                                                        "form_of": form_of}, status_code)


def _state(db: Any, execution_id: int | None) -> tuple[str, dict[str, Any] | None]:
    """working | ending (with Form ending's answer) | sent | failed: what the run of a send is at."""
    run = db.execute(select(Execution.status, Execution.response).where(Execution.id == execution_id)).one_or_none()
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
    try:
        parts = urlsplit(url) if isinstance(url, str) else None
    except ValueError:  # http://[…: no address at all
        return False
    return parts is not None and parts.scheme in ("http", "https") and bool(parts.netloc) \
        and not any(char in url for char in "\r\n\t")


def _sent_page(request: Request, environment: str, rest: str) -> Response:
    """A send's waiting page, for the browser that sent it, while it is kept. It shows the run's data, so it is never
    stored (render_anonymous_form): a shared computer's Back or history keeps none (review of plan 29, 8)."""
    path, _mark, send_id = rest.rpartition(SENT_MARK)
    path = outside.folded_path(path)
    again = f"{PREFIXES[environment]}/{path}"
    with request.app.state.database.session() as db:
        send = form_sends.find(db, send_id, request.cookies.get(SEND_COOKIE))
        if send is None or send.environment != environment or send.path != path:
            return _gone(request, form_of=again)
        found, answer = _state(db, send.execution_id)
    if found == "ending" and answer.get("mode") == "redirect":
        # a page that goes on, never a 303 elsewhere: right after a send the redirect is still the form's
        # submission, which the page's form-action 'self' blocks (review of plan 29, 1)
        found = "away" if _allowed_address(answer.get("url")) else "refused"
        answer = answer if found == "away" else None
    return render_anonymous_form(request, "form_sent.html", {
        "viewer": None, "state": found, "answer": answer or {}, "again": again})


# --- who may fill it in (Task 4) ------------------------------------------------------------------------------

def _address(found: dict[str, Any]) -> str:
    return f"{PREFIXES[found['environment']]}/{found['path']}"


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
            workflows.get_as(db, user, found["workflow_id"], "runner")
        except (Forbidden, NotFound):
            return _gone(request, 403, NOT_YOURS)
        db.expunge(user)
    return user


def _sign_in_page(request: Request, found: dict[str, Any], said: str | None = None, status_code: int = 401) -> Response:
    return render_anonymous_form(request, "form_sign_in.html", {
        "viewer": None, "form": _params(found), "action": _address(found),
        "problems": [Problem(said)] if said else []}, status_code)


def _guard(request: Request, found: dict[str, Any]) -> Response | User | None:
    """None or the person when the form may be filled in here; else the answer (sign-in, its page, 403)."""
    auth = _params(found).get("auth") or "none"
    if auth == "password":
        return None if _let_in(request, found) else _sign_in_page(request, found)
    if auth == "users":
        return _person(request, found)
    return None


def _sign_in(request: Request, found: dict[str, Any], data: dict[str, Any]) -> Response:
    """The form's own sign-in: right → its cookie and the form; 10 wrong tries a minute from one address → 429."""
    tries, client = request.app.state.password_tries, client_ip(request)
    form = f"form {found['workflow_id']}:{found['node_id']}"
    if not tries.allow(client, form):  # counted before the check: tries at once cannot pass the limit
        return _sign_in_page(request, found, TOO_MANY_TRIES, 429)
    with request.app.state.database.session() as db:
        row = form_logins.matches(db, found["workflow_id"], found["node_id"], str(data.get("username") or ""),
                                  str(data.get("password") or ""))
        updated_at = row.updated_at.isoformat() if row is not None else None
    if updated_at is None:
        return _sign_in_page(request, found, WRONG_LOGIN)
    tries.take_back(client, form)
    response = RedirectResponse(_address(found), status_code=303)
    response.set_cookie(_cookie_name(found), _login_cookie(request, found, updated_at), max_age=LOGIN_HOURS * 3600,
                        httponly=True, samesite="lax", secure=cookie_secure(request))
    return response


def _show(request: Request, environment: str, path: str) -> Response:
    if SENT_MARK in path:
        return _sent_page(request, environment, path)
    found = outside.find(request.app.state.database, environment, "form", path)
    if isinstance(found, str):
        return _gone(request)
    guarded = _guard(request, found)
    return guarded if isinstance(guarded, Response) else form_page(request, found)


def _browser_secret(request: Request) -> str:
    """The browser's secret, a new one when it has none of the shape Flowyard makes (CodeQL review of 7./8. 12.)."""
    kept = request.cookies.get(SEND_COOKIE) or ""
    return kept if SEND_SECRET.fullmatch(kept) else secrets.token_urlsafe(32)


def _keep_secret(request: Request, response: Response, secret: str) -> None:
    response.set_cookie(SEND_COOKIE, secret, max_age=int(form_sends.KEEP.total_seconds()), httponly=True,
                        samesite="lax", secure=cookie_secure(request))


async def _send(request: Request, environment: str, path: str) -> Response:
    found = await run_in_threadpool(outside.find, request.app.state.database, environment, "form", path)
    if isinstance(found, str):
        return _gone(request)
    if call_bodies.kind_of(request) not in (call_bodies.MULTIPART, call_bodies.URLENCODED):  # (review, 6)
        return _gone(request, 415, NOT_A_FORM)
    # who sends it, before its files are read (again at the send: Focus 5); a form's own sign-in is a send too
    guarded, params = await run_in_threadpool(_guard, request, found), _params(found)
    outsider = isinstance(guarded, Response)
    if outsider and params.get("auth") != "password":
        return guarded
    takes_files = not outsider and any(field["kind"] == "file" for field in params.get("fields") or [])
    try:
        data, files = await call_bodies.read(request, found["file_max"] if takes_files else 0)
    except call_bodies.TooLarge:
        return guarded if outsider else await run_in_threadpool(form_page, request, found, said=TOO_BIG, status_code=413)
    except call_bodies.Unreadable:
        return _gone(request, 400, NOT_A_FORM)
    try:
        return await run_in_threadpool(_checked_send, request, found, guarded, data, files)
    finally:
        for *_, readable in files:
            readable.close()


def _checked_send(request: Request, found: dict[str, Any], guarded: Any, data: dict[str, Any],
                  files: list[call_bodies.File]) -> Response:
    """The send once its body is read: from its page, by who may, by a person, its answers right; then its run and
    where its page waits, in one transaction. The same send once more is that one."""
    if not from_its_page(request, data.get("csrf_token")):
        return _gone(request, 403, NOT_FROM_PAGE)
    params = _params(found)
    if data.get("form_step") == "sign_in" and params.get("auth") == "password":
        return _sign_in(request, found, data)
    if isinstance(guarded, Response):
        return guarded
    fields = params.get("fields") or []
    wanted = {field["name"] for field in fields if field["kind"] == "file"}
    sent = [one for one in files if one[0] in wanted and file_size(one[3])]  # an empty input sends no file
    secret = _browser_secret(request)
    send_id = form_sends.id_of(data.get(PAGE_FIELD), secret, data, [(*one[:2], file_size(one[3])) for one in sent])
    waiting = RedirectResponse(f"{_address(found)}/sent/{send_id}", status_code=303)
    _keep_secret(request, waiting, secret)

    def taken_already() -> bool:
        with request.app.state.database.session() as db:
            return form_sends.find(db, send_id, secret) is not None

    if taken_already():
        return waiting

    def again(at: dict[str, Any], said: str | None, status_code: int, problems: dict[str, str] | None = None) -> Response:
        return form_page(request, at, typed=data, files=[one[0] for one in sent], said=said, problems=problems,
                         status_code=status_code)

    try:
        if not _a_person(request, found, data):  # the form's check (plan 44)
            return again(found, form_checks.NOT_A_PERSON, 422)
        values, problems = form_sends.values_of(fields, data, {one[0] for one in sent})
        if problems:
            return again(found, None, 422, problems)
        if isinstance(guarded, User):  # Flowyard's users: the run is theirs and says who sent it
            values["submitted_by"] = {"id": guarded.id, "name": guarded.name, "email": guarded.email}

        def queue(at: dict[str, Any]) -> None:
            outside.queue(request, {**at, "triggered_by": getattr(guarded, "id", None)}, {"json": values}, sent,
                          lambda db, run: form_sends.make(db, send_id, secret, at, run))

        try:
            queue(found)
        except WorkflowGone:  # saved while it was filled in or sent: the version of now takes it, unless it asks else
            now = outside.find(request.app.state.database, found["environment"], "form", found["path"])
            if isinstance(now, str):
                return _gone(request)
            if now["hook"] != found["hook"]:
                return again(now, CHANGED, 409)
            queue(now)
    except IntegrityError:  # the other click of a double one was first
        if not taken_already():
            raise
        return waiting
    except WorkflowGone:
        return _gone(request)
    except outside.CredentialUnread as unread:
        if (more := request.app.state.sparing.more("form")) is not None:
            log.warning("a form of workflow %s could not check its sender: %s%s", found["workflow_id"], unread, more)
        return again(found, NOT_NOW, 503)
    except outside.Moving:
        return again(found, maintenance.MOVING, 503)
    except QueueFull:
        return again(found, TOO_MANY, 429)
    except (FileTooLarge, RunFilesFull):
        return again(found, TOO_BIG, 413)
    request.app.state.workers.wake()
    return waiting


@router.get("/form/{path:path}", include_in_schema=False)
def production_form(request: Request, path: str) -> Response:
    return _show(request, "production", path)


@router.post("/form/{path:path}", include_in_schema=False)
async def production_send(request: Request, path: str) -> Response:
    return await _send(request, "production", path)


@router.get("/form-uat/{path:path}", include_in_schema=False)
def uat_form(request: Request, path: str) -> Response:
    return _show(request, "uat", path)


@router.post("/form-uat/{path:path}", include_in_schema=False)
async def uat_send(request: Request, path: str) -> Response:
    return await _send(request, "uat", path)


@router.get("/form-test/{path:path}", include_in_schema=False)
def test_form(request: Request, path: str) -> Response:
    return _show(request, "test", path)


@router.post("/form-test/{path:path}", include_in_schema=False)
async def test_send(request: Request, path: str) -> Response:
    return await _send(request, "test", path)
