# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Groups: the groups as cards (name, description, number of members, "May have API
keys of their own") with the dialogs New group, Edit, Members (add through a choice of the users,
remove) and Delete (design of users and API keys, section 5). The routes only call flowyard.groups,
which lets the admins of the instance change groups and nobody else ("You can't change
groups."). Every form comes back to the section with a toast, a change of the members with their
dialog open again (#group-<id>-members), so the next person is added at once; a refused form with
its dialog open and the problem at its field."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import groups, users_admin
from ...models import User
from ...models.groups import MAX_GROUP_DESCRIPTION, MAX_GROUP_NAME
from ...projects import Invalid
from ..base import DB, client_ip, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, problems_of
from ..overview import number
from . import page

router = APIRouter()


@page.section("groups")
def groups_context(request: Request, db: Session, user: User) -> dict[str, Any]:
    """The cards; the Members dialog, with its choice of every account, only of the group the address
    names (?group=<id>, or the group of a refused form): groups × accounts drew every account into
    every group's dialog (a directory may be large)."""
    chosen = number(request.query_params.get("group") or str(request.path_params.get("group_id") or ""))
    cards = []
    for group in groups.list(db, user):
        card: dict[str, Any] = {"group": group}
        if group.id == chosen:
            members = groups.members(db, user, group.id)
            inside = {member.id for member in members}
            card.update(members=members, candidates=[(str(person.id), person.name)
                                                     for person in users_admin.list_users(db, user)
                                                     if person.id not in inside])
        cards.append(card)
    return {"groups": cards, "max_group_name": MAX_GROUP_NAME, "max_group_description": MAX_GROUP_DESCRIPTION}


def _back_to_members(group_id: int, code: str) -> RedirectResponse:
    """To the section with the group's Members dialog open again."""
    return RedirectResponse(f"/settings?section=groups&group={group_id}&saved={code}#group-{group_id}-members",
                            status_code=303)


@router.post("/settings/groups")
def create_group(request: Request, _csrf: None = Depends(require_csrf), name: str = Form(""),
                 description: str = Form(""), may_have_api_keys: str = Form(""),
                 user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    try:
        groups.create(db, user, name=name, description=description, may_have_api_keys=bool(may_have_api_keys),
                      ip=client_ip(request))
    except Invalid as refused:
        return page.refused(request, db, user, "groups", problems_of(refused), dialog="new-group",
                            form={"name": name, "description": description, "may_have_api_keys": bool(may_have_api_keys)})
    db.commit()
    return page.back("groups", "group_created")


@router.post("/settings/groups/{group_id}")
def edit_group(request: Request, group_id: int, _csrf: None = Depends(require_csrf), name: str = Form(""),
               description: str = Form(""), may_have_api_keys: str = Form(""),
               user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    before = groups.get(db, user, group_id)
    try:
        after = groups.update(db, user, group_id, name=name, description=description,
                              may_have_api_keys=bool(may_have_api_keys), ip=client_ip(request))
    except Invalid as refused:
        return page.refused(request, db, user, "groups", problems_of(refused, suffix=f"-{group_id}"),
                            dialog=f"group-{group_id}-edit",
                            form={"name": name, "description": description, "may_have_api_keys": bool(may_have_api_keys)})
    db.commit()
    same = (before.name, before.description, before.may_have_api_keys) == \
        (after.name, after.description, after.may_have_api_keys)
    return page.back("groups", NOTHING_CHANGED if same else "group_saved")


@router.post("/settings/groups/{group_id}/delete")
def delete_group(request: Request, group_id: int, _csrf: None = Depends(require_csrf),
                 user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    groups.delete(db, user, group_id, ip=client_ip(request))
    db.commit()
    return page.back("groups", "group_deleted")


@router.post("/settings/groups/{group_id}/members")
def add_member(request: Request, group_id: int, _csrf: None = Depends(require_csrf), user_id: str = Form(""),
               user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    try:
        groups.add_member(db, user, group_id, number(user_id) or 0, ip=client_ip(request))
    except Invalid as refused:
        return page.refused(request, db, user, "groups", problems_of(refused, suffix=f"-{group_id}"),
                            dialog=f"group-{group_id}-members")
    db.commit()
    return _back_to_members(group_id, "group_member_added")


@router.post("/settings/groups/{group_id}/members/{user_id}/admin")
def set_group_admin(request: Request, group_id: int, user_id: int, _csrf: None = Depends(require_csrf),
                    on: str = Form(""), user: User = Depends(require_instance_admin),
                    db: Session = DB) -> Response:
    """Mark a member as the group's group admin, or not (plan 28d)."""
    groups.set_admin(db, user, group_id, user_id, on == "1", ip=client_ip(request))
    db.commit()
    return _back_to_members(group_id, "group_admin_saved")


@router.post("/settings/groups/{group_id}/members/{user_id}/remove")
def remove_member(request: Request, group_id: int, user_id: int, _csrf: None = Depends(require_csrf),
                  user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    groups.remove_member(db, user, group_id, user_id, ip=client_ip(request))
    db.commit()
    return _back_to_members(group_id, "group_member_removed")
