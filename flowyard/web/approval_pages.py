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

from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from starlette.datastructures import FormData

from .. import audit, i18n, instance_settings
from ..i18n_keys import N_
from ..models import Approval, Execution, GroupMember, User, Workflow, utcnow
from ..runs import approvals
from .base import client_ip, from_its_page, posted, render_anonymous_form, through_key
from .form_pages import say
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


def _by(approval: Approval) -> str:
    """Who answered, for the page of a request: a name; only the admins see other people's email."""
    by = approval.answered_by or ""
    return i18n.translate(N_("somebody with the link")) if by == approvals.BY_LINK else by


def may_answer(db: Any, approval: Approval, user: User | None) -> bool:
    """Whether `user` may answer this request of the signed-in mode: a chosen user, or a member of a chosen group (named
    by number, which is never another's: models/users.py)."""
    if user is None or user.disabled:
        return False
    chosen = set(approval.approvers or [])
    if f"user-{user.id}" in chosen:
        return True
    groups = {int(one.split("-", 1)[1]) for one in chosen if one.startswith("group-")}
    return bool(groups) and db.scalar(select(GroupMember.user_id).where(
        GroupMember.user_id == user.id, GroupMember.group_id.in_(groups)).limit(1)) is not None


def record(db: Any, approval: Approval, answer: str, *, actor: User | None, ip: str | None) -> None:
    audit.record(db, "approval.answered", actor=actor, actor_email=None if actor else "link",
                 target_type="execution", target_id=approval.execution_id,
                 details={"answer": answer, "step": approval.node_id}, ip=ip)


HEADINGS = {"approval": N_("Approval"), "form": N_("Form")}


def _said(request: Request, kind: str, said: str, status_code: int = 200, **values: Any) -> Response:
    return say(request, HEADINGS[kind], said, status_code, **values)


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
    unknown, client = request.app.state.unknown_links, client_ip(request)
    if unknown.blocked(client):
        return _said(request, kind, TOO_MANY, 429)
    allowed = False
    with request.app.state.database.session() as db:
        found = _find(db, token)
        user = _viewer(request, db)
        if found is not None and found[0].mode == "signed_in" and user is not None:
            allowed = may_answer(db, found[0], user)
        zone = instance_settings.time_zone(db)
    if found is None or found[0].kind != kind:  # an approval's link never opens a form, nor the other way
        unknown.count(client)
        return _said(request, kind, CLOSED, 404)
    approval, name = found
    address = approvals.link("", token, kind)
    if approval.mode == "signed_in" and approval.state in ("open", "answered", "expired"):  # who first (review)
        if user is None:
            return RedirectResponse("/login?next=" + quote(address, safe=""), status_code=303)
        if not allowed:
            return _said(request, kind, NOT_YOURS, 403)
    if approval.state == "answered" and kind == "form":
        return _said(request, kind, N_("Filled by {by}, {when}."), by=_by(approval),
                     when=moment_text(approval.answered_at, zone))
    if approval.state == "answered":
        return _said(request, kind, N_("{answer} by {by}, {when}."), answer=i18n.translate(ANSWERS.get(approval.answer or "", "")),
                     by=_by(approval), when=moment_text(approval.answered_at, zone))
    if approval.state == "expired" or (approval.state == "open" and approval.valid_until is not None
                                       and approval.valid_until <= utcnow()):  # the scheduler has not looked yet
        return _said(request, kind, EXPIRED)
    if approval.state != "open":
        return _said(request, kind, CLOSED, 404)
    return approval, name, user, zone


def _show(request: Request, token: str, problem: str | None = None, status_code: int = 200,
          comment: str = "") -> Response:
    guarded = _guard(request, token)
    if isinstance(guarded, Response):
        return guarded
    approval, name, _user, zone = guarded
    return render_anonymous_form(request, "approval.html", {
        "viewer": None, "approval": approval, "workflow_name": name, "action": f"/approval/{token}", "problem": problem,
        "comment": comment,
        "until": moment_text(approval.valid_until, zone) if approval.valid_until else None}, status_code)


@router.get("/approval/{token}")
def approval_page(request: Request, token: str) -> Response:
    return _show(request, token)


@router.post("/approval/{token}")
def approval_answer(request: Request, token: str, data: FormData = Depends(posted)) -> Response:
    guarded = _guard(request, token)
    if isinstance(guarded, Response):
        return guarded
    if not from_its_page(request, data.get("csrf_token")):
        return _said(request, "approval", NOT_FROM_PAGE, 403)
    approval, _name, user, _zone = guarded
    answer = str(data.get("answer") or "")
    if answer not in ANSWERS:
        return _show(request, token)
    comment = approvals.comment_of(data.get("comment")) if approval.comment_on else ""
    if len(comment) > MAX_COMMENT:
        return _show(request, token, COMMENT_TOO_LONG, 400, comment)
    by = user.name if approval.mode == "signed_in" and user is not None else approvals.BY_LINK
    with request.app.state.database.session() as db:
        taken = approvals.answer(db, approval.id, answer=answer, by=by, comment=comment or None, now=utcnow())
        if taken:
            record(db, approval, answer, actor=user if approval.mode == "signed_in" else None, ip=client_ip(request))
    if not taken:
        return _show(request, token)  # answered meanwhile: says by whom
    request.app.state.workers.wake()  # its run is queued again: a worker takes it now
    return _said(request, "approval", THANKS)
