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
from starlette.concurrency import run_in_threadpool

from .. import audit, instance_settings
from ..files import FileTooLarge, RunFilesFull
from ..models import Approval, utcnow
from ..runs import approvals, form_sends, run_files
from . import call_bodies
from .approval_pages import NOT_FROM_PAGE, THANKS, _guard, _said
from .base import client_ip, from_its_page
from .form_pages import NOT_A_FORM, TOO_BIG, file_size, render_form

router = APIRouter()


class _Late(Exception):
    """Another send was first, or the run ended."""


def _file_max(request: Request) -> int:
    with request.app.state.database.session() as db:
        return instance_settings.file_max_bytes(db)


def _form_page(request: Request, approval: Approval, token: str, **shown: Any) -> Response:
    form = approval.form or {}
    return render_form(request, {**form, "title": form.get("title") or approval.title}, f"/fill/{token}",
                       file_max=_file_max(request), **shown)


@router.get("/fill/{token}")
def fill_page(request: Request, token: str) -> Response:
    guarded = _guard(request, token, "form")
    if isinstance(guarded, Response):
        return guarded
    return _form_page(request, guarded[0], token)


def _keep_files(db: Any, store: Any, execution_id: int, sent: list[call_bodies.File], made: list[str]) -> dict[str, Any]:
    """The files sent, kept as the run's files in `db`'s transaction: {field: the file's ref}; `made` gets their ids."""
    file_max = instance_settings.file_max_bytes(db)
    left = instance_settings.run_files_max_bytes(db) - run_files.size_of(db, execution_id)  # they join the run's
    kept = {}
    for name, file_name, kind, readable in sent:
        ref = store.put(db, readable, execution_id=execution_id, name=file_name, mime=kind, max_bytes=file_max,
                        run_left=left)
        made.append(ref.id)
        left -= ref.size
        kept[name] = ref.to_json()
    return kept


def _fill(request: Request, token: str, guarded: Any, data: dict[str, Any], files: list[call_bodies.File]) -> Response:
    approval, _name, user, _zone = guarded
    if not from_its_page(request, data.get("csrf_token")):
        return _said(request, "form", NOT_FROM_PAGE, 403)
    fields = (approval.form or {}).get("fields") or []
    wanted = _file_fields(approval)
    sent = [one for one in files if one[0] in wanted and file_size(one[3])]
    values, problems = form_sends.values_of(fields, data, {one[0] for one in sent})
    if problems:
        return _form_page(request, approval, token, typed=data, files=[one[0] for one in sent], problems=problems,
                          status_code=422)
    signed_in = approval.mode == "signed_in" and user is not None
    by = user.name if signed_in else approvals.BY_LINK
    store, made = request.app.state.files, []
    try:
        with request.app.state.database.session() as db:  # the files and the fill in one transaction (review, M5)
            kept = _keep_files(db, store, approval.execution_id, sent, made)
            if kept:
                values["_files"] = kept  # the step puts them into its items' files
            if not approvals.fill(db, approval.id, values=values, by=by, now=utcnow()):
                raise _Late()
            audit.record(db, "form.filled", actor=user if signed_in else None,
                         actor_email=None if signed_in else "link",
                         target_type="execution", target_id=approval.execution_id, details={"step": approval.node_id},
                         ip=client_ip(request))
    except BaseException as error:  # what was kept of its files is nobody's
        for file_id in made:
            store.remove(approval.execution_id, file_id)
        if isinstance(error, _Late):
            return fill_page(request, token)  # says by whom
        if isinstance(error, (FileTooLarge, RunFilesFull)):
            return _form_page(request, approval, token, typed=data, files=[one[0] for one in sent], said=TOO_BIG,
                              status_code=413)
        raise
    request.app.state.workers.wake()
    return _said(request, "form", THANKS, form_of=f"/fill/{token}")


def _file_fields(approval: Approval) -> set[str]:
    return {field["name"] for field in (approval.form or {}).get("fields") or [] if field.get("kind") == "file"}


@router.post("/fill/{token}")
async def fill_send(request: Request, token: str) -> Response:
    guarded = await run_in_threadpool(_guard, request, token, "form")  # before its files are read
    if isinstance(guarded, Response):
        return guarded
    file_max = await run_in_threadpool(_file_max, request) if _file_fields(guarded[0]) else 0
    try:
        data, files = await call_bodies.read(request, file_max)
    except call_bodies.TooLarge:
        return await run_in_threadpool(_form_page, request, guarded[0], token, said=TOO_BIG, status_code=413)
    except call_bodies.Unreadable:
        return _said(request, "form", NOT_A_FORM, 400)
    try:
        return await run_in_threadpool(_fill, request, token, guarded, data if isinstance(data, dict) else {}, files)
    finally:
        for *_, readable in files:
            readable.close()
