# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page Groups (plan 28d; the owner, 3. 12.): everybody sees the groups they are in (an instance admin every
group); a group admin opens its Members window (?group=<id>#group-<id>-members) to add people and remove those
flowyard.groups lets them. Making, renaming, describing and deleting groups stay in Settings → Groups."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import groups
from ..models import User
from ..projects import FieldProblem, Invalid
from ..text_keys import fold
from .base import client_ip, get_db, render, require_csrf, require_user
from .forms import opened_dialog, problems_of
from .overview import number

router = APIRouter()


def _back(group_id: int, code: str) -> RedirectResponse:
    return RedirectResponse(f"/groups?group={group_id}&saved={code}#group-{group_id}-members", status_code=303)


def groups_page(request: Request, db: Session, user: User, *, problems: list[Any] | None = None,
                open_form: str | None = None, status_code: int = 200) -> Response:
    chosen = number(request.query_params.get("group") or str(request.path_params.get("group_id") or ""))
    cards = []
    for group in groups.mine(db, user):
        card: dict[str, Any] = {"group": group}
        if group.i_manage and group.id == chosen:
            members = groups.members(db, user, group.id)
            inside = {member.id for member in members}
            card["members"] = [{"member": member, "removable": groups.may_remove(user, member.group_admin, member.source)}
                               for member in members]
            # by the folded name in Python, as every list of people (review of 3. 12., 13: the databases sort apart)
            found = db.execute(select(User.id, User.name).where(User.disabled.is_(False))).all()
            card["candidates"] = [(str(row.id), row.name) for row in sorted(found, key=lambda row: (fold(row.name), row.id))
                                  if row.id not in inside]
        cards.append(card)
    return render(request, "groups.html", {"section": "groups", "cards": cards, "problems": problems or [],
                                           "open_form": open_form}, status_code)


@router.get("/groups")
def my_groups(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    return groups_page(request, db, user)


@router.post("/groups/{group_id}/members")
def add_member(request: Request, group_id: int, _csrf: None = Depends(require_csrf), user_id: str = Form(""),
               user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    chosen = number(user_id)
    try:
        if chosen is None:
            raise Invalid([FieldProblem("user_id", groups.USER_UNKNOWN)])
        groups.add_member(db, user, group_id, chosen, ip=client_ip(request))
    except Invalid as refused:
        db.rollback()
        problems = problems_of(refused, {"user_id": f"user_id-{group_id}"})
        return groups_page(request, db, user, problems=problems, status_code=422,
                           open_form=opened_dialog(f"group-{group_id}-members", problems))
    db.commit()
    return _back(group_id, "group_member_added")


@router.post("/groups/{group_id}/leave")
def leave_group(request: Request, group_id: int, _csrf: None = Depends(require_csrf),
                user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """Leave the group (the owner, 3. 12.)."""
    groups.leave(db, user, group_id, ip=client_ip(request))
    db.commit()
    return RedirectResponse("/groups?saved=group_left", status_code=303)


@router.post("/groups/{group_id}/members/{user_id}/remove")
def remove_member(request: Request, group_id: int, user_id: int, _csrf: None = Depends(require_csrf),
                  user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    groups.remove_member(db, user, group_id, user_id, ip=client_ip(request))
    db.commit()
    return _back(group_id, "group_member_removed")
