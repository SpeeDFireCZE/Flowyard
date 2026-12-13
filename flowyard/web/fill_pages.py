# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page of a form a run waits for (plan 49; spec 2026-12-05 the step Form): /fill/<token>.

As Approval's page (approval_pages: the request found by its token, the sign-in first and only the chosen people
when the step wants them, the first send wins, a closed request says so), with the step's form instead of Approve and
Reject: plan 44's pages and fields shown by another's value (form_pages.pages_of, form.html), a send checked field by
field (form_sends.values_of), its files kept as the run's files. A good send wakes the run with the values."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool
from starlette.formparsers import MultiPartException

from .. import audit, instance_settings
from ..files import FileTooLarge, RunFilesFull
from ..models import Approval, RunFile, utcnow
from ..runs import approvals, form_sends
from . import webhooks
from .approval_pages import NOT_FROM_PAGE, THANKS, _guard, _said, answered_by
from .base import CSRF_COOKIE, client_ip, cookie_name, render_anonymous_form
from .form_pages import TOO_BIG, _has_content, pages_of
from .forms import Problem

router = APIRouter()


def _form_page(request: Request, approval: Approval, token: str, *, typed: dict[str, Any] | None = None,
               problems: dict[str, str] | None = None, said: str | None = None, status_code: int = 200) -> Response:
    form = approval.form or {}
    shown = [Problem(message, field=f"form-{name}") for name, message in (problems or {}).items()]
    if said:
        shown.insert(0, Problem(said))
    pages, first = pages_of(form.get("fields") or [], problems)
    return render_anonymous_form(request, "form.html", {
        "viewer": None, "typed": typed or {}, "problems": shown, "pages": pages, "first_problem_page": first,
        "form": {"title": form.get("title") or approval.title, "description": form.get("description") or "",
                 "send_label": form.get("send_label") or ""},
        "captcha": {"kind": "none"}, "action": f"/fill/{token}"}, status_code, may_be_stored=True)


def _show(request: Request, token: str) -> Response:
    guarded = _guard(request, token, "form")
    if isinstance(guarded, Response):
        return guarded
    return _form_page(request, guarded[0], token)


def _caps(request: Request, execution_id: int) -> dict[str, int]:
    """How big a file may be, and how much the run may still keep (plan 49: its files join the run's)."""
    with request.app.state.database.session() as db:
        used = db.scalar(select(func.coalesce(func.sum(RunFile.size), 0)).where(RunFile.execution_id == execution_id))
        return {"file_max": instance_settings.file_max_bytes(db),
                "files_max": max(0, instance_settings.run_files_max_bytes(db) - int(used or 0))}


def _keep_files(db: Any, store: Any, execution_id: int, sent: list[tuple[str, str, str, Any]], left: int,
                file_max: int, made: list[str]) -> dict[str, Any]:
    """The files sent, kept as the run's files in `db`'s transaction: {field: the file's ref}; `made` gets their ids."""
    kept = {}
    for name, file_name, kind, readable in sent:
        ref = store.put(db, readable, execution_id=execution_id, name=file_name, mime=kind, max_bytes=file_max,
                        run_left=left)
        made.append(ref.id)
        left -= ref.size
        kept[name] = ref.to_json()
    return kept


def _forget(store: Any, execution_id: int, made: list[str]) -> None:
    for file_id in made:
        store.remove(execution_id, file_id)


def _fill(request: Request, token: str, data: dict[str, Any], files: list[tuple[str, str, str, Any]]) -> Response:
    guarded = _guard(request, token, "form")
    if isinstance(guarded, Response):
        return guarded
    approval, _name, user, _zone = guarded
    if not isinstance(data.get("csrf_token"), str) or not request.app.state.csrf.verify_before_sign_in(
            data["csrf_token"], request.cookies.get(cookie_name(request, CSRF_COOKIE)) or ""):
        return _said(request, NOT_FROM_PAGE, 403)
    fields = (approval.form or {}).get("fields") or []
    wanted = {field["name"] for field in fields if field.get("kind") == "file"}
    sent = [one for one in files if one[0] in wanted and _has_content(one[3])]
    values, problems = form_sends.values_of(fields, data, {one[0] for one in sent})
    typed = {name: value for name, value in data.items() if name != "csrf_token"}
    if problems:
        return _form_page(request, approval, token, typed=typed, problems=problems, status_code=422)
    caps = _caps(request, approval.execution_id)
    signed_in = approval.mode == "signed_in" and user is not None
    by = answered_by(user) if signed_in else "link"
    store, made = request.app.state.files, []
    with request.app.state.database.session() as db:  # the files and the fill in one transaction (review, M5)
        try:
            kept = _keep_files(db, store, approval.execution_id, sent, caps["files_max"], caps["file_max"], made)
        except (FileTooLarge, RunFilesFull):
            db.rollback()
            _forget(store, approval.execution_id, made)
            return _form_page(request, approval, token, typed=typed, said=TOO_BIG, status_code=413)
        if kept:
            values["_files"] = kept  # the step puts them into its items' files
        taken = approvals.fill(db, approval.id, values=values, by=by, now=utcnow())
        if taken:
            audit.record(db, "form.filled", actor=user if signed_in else None,
                         actor_email=None if signed_in else "link",
                         target_type="execution", target_id=approval.execution_id, details={"step": approval.node_id},
                         ip=client_ip(request))
        else:  # another send won, or the run ended: its files are not kept
            db.rollback()
            _forget(store, approval.execution_id, made)
    if not taken:
        return _show(request, token)  # filled meanwhile: says by whom
    if request.app.state.workers is not None:
        request.app.state.workers.wake()
    return _said(request, THANKS)


@router.get("/fill/{token}")
async def fill_page(request: Request, token: str) -> Response:
    return await run_in_threadpool(_show, request, token)


@router.post("/fill/{token}")
async def fill_send(request: Request, token: str) -> Response:
    found = await run_in_threadpool(_limits, request)
    try:
        data, files = await webhooks._body(request, found)
    except webhooks._TooLarge:
        return _said(request, TOO_BIG, 413)
    except (MultiPartException, ValueError, RecursionError):
        return _said(request, TOO_BIG, 400)
    try:
        return await run_in_threadpool(_fill, request, token, data if isinstance(data, dict) else {}, files)
    finally:
        for *_, readable in files:
            readable.close()


def _limits(request: Request) -> dict[str, Any]:
    with request.app.state.database.session() as db:
        return {"file_max": instance_settings.file_max_bytes(db), "files_max": instance_settings.run_files_max_bytes(db)}

