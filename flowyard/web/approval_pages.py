# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page of a request of Approval (plan 35; spec 2026-12-04-flowyard-approval-design.md, 3): /approval/<token>.

- Anyone with the link answers (mode link), or only the people and groups chosen in the step, signed in (mode
  signed_in): a person signed out is sent to sign in and back; anyone else sees that they may not answer, never the
  request's text.
- The first answer wins; a request answered, expired or closed (its run ended, its workflow in the trash) never shows
  its text again: it says what happened.
- The page has the public look of the form pages and their token against forgery (bound to the browser's cookie);
  addresses that guess tokens are slowed down. Each answer goes to the audit log."""
from __future__ import annotations

import threading
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select, true
from starlette.concurrency import run_in_threadpool

from .. import audit, i18n, instance_settings
from ..i18n_keys import N_
from ..login_throttle import RateLimiter, _keys
from ..models import Approval, Execution, Group, GroupMember, User, Workflow, utcnow
from ..runs import approvals
from .base import CSRF_COOKIE, client_ip, cookie_name, render_anonymous_form, through_key
from .runs import moment_text

router = APIRouter()

CLOSED = N_("This request is closed.")
EXPIRED = N_("This request expired.")
THANKS = N_("Thanks, your answer was taken.")
NOT_YOURS = N_("You may not answer this request.")
NOT_FROM_PAGE = N_("The answer was not sent from its page. Open the link again.")
COMMENT_TOO_LONG = N_("A comment has at most 2000 characters.")
TOO_MANY = N_("Too many tries. Wait a minute.")
ANSWERS = {"approved": N_("Approved"), "rejected": N_("Rejected")}
MAX_COMMENT = 2000

_misses_lock = threading.Lock()
_misses = RateLimiter(limit=30, window_seconds=60)  # unknown tokens from one client a minute


def answered_by(user: User) -> str:
    return f"{user.name} ({user.email})"


def may_answer(db: Any, approval: Approval, user: User | None) -> bool:
    """Whether `user` may answer this request of the signed-in mode: a chosen user, or a member of a chosen group,
    there since before the run was queued. The run names them by number in its own copy of the steps, and SQLite gives
    a new account or group the number of the deleted highest one (code review of the audit of 12. 12.: a run that
    waited asked the newcomer); who the steps name was there when they were saved, so before any run of them."""
    if user is None or user.disabled:
        return False
    queued = db.scalar(select(Execution.queued_at).where(Execution.id == approval.execution_id))
    chosen = set(approval.approvers or [])
    if f"user-{user.id}" in chosen and (queued is None or user.created_at <= queued):
        return True
    groups = {int(one.split("-", 1)[1]) for one in chosen if one.startswith("group-")}
    older = true() if queued is None else Group.created_at <= queued
    return bool(groups) and db.scalar(select(GroupMember.user_id).join(Group, Group.id == GroupMember.group_id).where(
        GroupMember.user_id == user.id, GroupMember.group_id.in_(groups), older).limit(1)) is not None


def record(db: Any, approval: Approval, answer: str, *, actor: User | None, ip: str | None) -> None:
    audit.record(db, "approval.answered", actor=actor, actor_email=None if actor else "link",
                 target_type="execution", target_id=approval.execution_id,
                 details={"answer": answer, "step": approval.node_id}, ip=ip)


def _page(request: Request, name: str, context: dict[str, Any], status_code: int = 200) -> Response:
    return render_anonymous_form(request, name, {"viewer": None, **context}, status_code)


def _said(request: Request, said: str, status_code: int = 200, **values: Any) -> Response:
    return _page(request, "approval_gone.html", {"said": said, "values": values}, status_code)


def _find(db: Any, token: str) -> tuple[Approval, str] | None:
    """The request and its workflow's name; None when unknown or its workflow is in the trash."""
    approval = approvals.by_token(db, token)
    if approval is None:
        return None
    found = db.execute(select(Workflow.name, Workflow.deleted_at).join(Execution, Execution.workflow_id == Workflow.id)
                       .where(Execution.id == approval.execution_id)).one_or_none()
    if found is None or found.deleted_at is not None:
        return None
    db.expunge(approval)
    return approval, found.name


def _viewer(request: Request, db: Any) -> User | None:
    viewer = request.state.viewer
    if viewer is None or through_key(request):
        return None
    user = db.get(User, viewer["id"])
    if user is not None:
        db.expunge(user)
    return user


def _guard(request: Request, token: str, kind: str = "approval") -> tuple[Approval, str, User | None, ZoneInfo] | Response:
    """The open request of `kind` (an approval, or a form a run waits for: plan 49), its workflow's name, who answers
    and the instance's time zone; else the page to show instead."""
    client = _keys(client_ip(request))[0]
    with _misses_lock:
        if _misses.blocked(client):
            return _said(request, TOO_MANY, 429)
    allowed = False
    with request.app.state.database.session() as db:
        found = _find(db, token)
        user = _viewer(request, db)
        if found is not None and found[0].mode == "signed_in" and user is not None:
            allowed = may_answer(db, found[0], user)
        zone = instance_settings.time_zone(db)
    if found is None or found[0].kind != kind:  # an approval's link never opens a form, nor the other way
        with _misses_lock:
            _misses.hit(client)
        return _said(request, CLOSED, 404)
    approval, name = found
    address = approvals.link("", token, kind)
    if approval.mode == "signed_in" and approval.state in ("open", "answered", "expired"):  # who first (review)
        if user is None:
            return RedirectResponse("/login?next=" + quote(address, safe=""), status_code=303)
        if not allowed:
            return _said(request, NOT_YOURS, 403)
    if approval.state == "answered" and kind == "form":
        return _said(request, N_("Filled by {by}, {when}."), by=approval.answered_by or "",
                     when=moment_text(approval.answered_at, zone))
    if approval.state == "answered":
        return _said(request, N_("{answer} by {by}, {when}."), answer=i18n.translate(ANSWERS.get(approval.answer or "", "")),
                     by=approval.answered_by or "", when=moment_text(approval.answered_at, zone))
    if approval.state == "expired":
        return _said(request, EXPIRED)
    if approval.state != "open":
        return _said(request, CLOSED, 404)
    return approval, name, user, zone


def _show(request: Request, token: str, problem: str | None = None, status_code: int = 200) -> Response:
    guarded = _guard(request, token)
    if isinstance(guarded, Response):
        return guarded
    approval, name, _user, zone = guarded
    return _page(request, "approval.html", {
        "approval": approval, "workflow_name": name, "action": f"/approval/{token}", "problem": problem,
        "until": moment_text(approval.valid_until, zone) if approval.valid_until else None}, status_code)


def _answer(request: Request, token: str, data: dict[str, Any]) -> Response:
    if not request.app.state.csrf.verify_before_sign_in(str(data.get("csrf_token") or ""),
                                                        request.cookies.get(cookie_name(request, CSRF_COOKIE)) or ""):
        guarded = _guard(request, token)  # a page it may not see says so first
        return guarded if isinstance(guarded, Response) else _said(request, NOT_FROM_PAGE, 403)
    guarded = _guard(request, token)
    if isinstance(guarded, Response):
        return guarded
    approval, _name, user, _zone = guarded
    answer = str(data.get("answer") or "")
    if answer not in ANSWERS:
        return _show(request, token)
    comment = str(data.get("comment") or "").strip() if approval.comment_on else ""
    if len(comment) > MAX_COMMENT:
        return _show(request, token, COMMENT_TOO_LONG, 400)
    by = answered_by(user) if approval.mode == "signed_in" and user is not None else "link"
    with request.app.state.database.session() as db:
        taken = approvals.answer(db, approval.id, answer=answer, by=by, comment=comment or None, now=utcnow())
        if taken:
            record(db, approval, answer, actor=user if approval.mode == "signed_in" else None, ip=client_ip(request))
    if not taken:
        return _show(request, token)  # answered meanwhile: says by whom
    if request.app.state.workers is not None:  # its run is queued again: a worker takes it now
        request.app.state.workers.wake()
    return _said(request, THANKS)


@router.get("/approval/{token}")
async def approval_page(request: Request, token: str) -> Response:
    return await run_in_threadpool(_show, request, token)


@router.post("/approval/{token}")
async def approval_answer(request: Request, token: str) -> Response:
    form = await request.form()
    data = {key: form.get(key) for key in ("csrf_token", "answer", "comment")}
    return await run_in_threadpool(_answer, request, token, data)
