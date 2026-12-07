# SPDX-License-Identifier: AGPL-3.0-or-later
"""/api/v1/groups and /api/v1/groups/{id}/members: the groups of users (design of users and API
keys, R8 and R16). The routes only call flowyard.groups, which decides who may do what.

Anybody signed in reads the ids and names of the groups, for choosing the members of a project;
their details and members only an admin of the instance reads (403 for the members). An
API key with the scope users:read reads the ids and names only (R16), the members not at all. The
admins create, change and delete groups and choose their members; anybody else gets
403 {"error": "forbidden", "message": "You can't change groups."}. PATCH sets what its body names
(a key left out, or null, keeps its value)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import groups
from ...models import User
from ...principals import Viewer
from ..base import client_ip, get_db, require_principal, require_user, through_key
from . import Body, listing, timestamp

router = APIRouter(prefix="/api/v1")


class NewGroup(Body):
    name: str
    description: str = ""
    may_have_api_keys: bool = False


class GroupChanges(Body):
    """What a change sets; a key left out (or null) keeps its value."""

    name: str | None = None
    description: str | None = None
    may_have_api_keys: bool | None = None


class NewGroupMember(Body):
    user_id: int


def group_json(entry: groups.GroupRow | groups.GroupName) -> dict[str, Any]:
    """A group as the reader may see it: id and name for anybody (R16), every detail for an
    admin."""
    if isinstance(entry, groups.GroupName):
        return {"id": entry.id, "name": entry.name}
    return {"id": entry.id, "name": entry.name, "description": entry.description,
            "may_have_api_keys": entry.may_have_api_keys, "member_count": entry.member_count,
            "created_at": timestamp(entry.created_at), "updated_at": timestamp(entry.updated_at)}


def _readable(request: Request, entry: groups.GroupRow | groups.GroupName) -> groups.GroupRow | groups.GroupName:
    """Through a key the name only (R16), also for an admin's own key."""
    return groups.GroupName(entry.id, entry.name) if through_key(request) else entry


def member_json(member: groups.MemberRow) -> dict[str, Any]:
    return {"id": member.id, "name": member.name, "email": member.email, "group_admin": member.group_admin}


@router.get("/groups")
def list_groups(request: Request, viewer: Viewer = Depends(require_principal("users:read")),
                db: Session = Depends(get_db)) -> dict[str, Any]:
    return listing([group_json(_readable(request, entry)) for entry in groups.list(db, viewer)])


@router.post("/groups", status_code=201)
def create_group(request: Request, body: NewGroup, user: User = Depends(require_user),
                 db: Session = Depends(get_db)) -> dict[str, Any]:
    created = groups.create(db, user, name=body.name, description=body.description,
                            may_have_api_keys=body.may_have_api_keys, ip=client_ip(request))
    db.commit()
    return group_json(created)


@router.get("/groups/{group_id}")
def get_group(request: Request, group_id: int, viewer: Viewer = Depends(require_principal("users:read")),
              db: Session = Depends(get_db)) -> dict[str, Any]:
    return group_json(_readable(request, groups.get(db, viewer, group_id)))


@router.patch("/groups/{group_id}")
def change_group(request: Request, group_id: int, body: GroupChanges, user: User = Depends(require_user),
                 db: Session = Depends(get_db)) -> dict[str, Any]:
    changed = groups.update(db, user, group_id, name=body.name, description=body.description,
                            may_have_api_keys=body.may_have_api_keys, ip=client_ip(request))
    db.commit()
    return group_json(changed)


@router.delete("/groups/{group_id}", status_code=204)
def delete_group(request: Request, group_id: int, user: User = Depends(require_user),
                 db: Session = Depends(get_db)) -> Response:
    groups.delete(db, user, group_id, ip=client_ip(request))
    db.commit()
    return Response(status_code=204)


@router.get("/groups/{group_id}/members")
def list_group_members(group_id: int, user: User = Depends(require_user),
                       db: Session = Depends(get_db)) -> dict[str, Any]:
    return listing([member_json(member) for member in groups.members(db, user, group_id)])


@router.post("/groups/{group_id}/members", status_code=201)
def add_group_member(request: Request, group_id: int, body: NewGroupMember, user: User = Depends(require_user),
                     db: Session = Depends(get_db)) -> dict[str, Any]:
    member = groups.add_member(db, user, group_id, body.user_id, ip=client_ip(request))
    db.commit()
    return member_json(member)


@router.delete("/groups/{group_id}/members/{user_id}", status_code=204)
def remove_group_member(request: Request, group_id: int, user_id: int, user: User = Depends(require_user),
                        db: Session = Depends(get_db)) -> Response:
    groups.remove_member(db, user, group_id, user_id, ip=client_ip(request))
    db.commit()
    return Response(status_code=204)
