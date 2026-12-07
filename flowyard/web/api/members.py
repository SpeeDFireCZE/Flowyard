# SPDX-License-Identifier: AGPL-3.0-or-later
"""/api/v1/projects/{id}/members: the people and groups of a project, each with a role (design of
users and API keys, R4 and R6); /api/v1/workflows/{id}/members: those granted one workflow on top
of their role in its project (design of roles and workflow permissions, W3). The routes only call
flowyard.project_members and flowyard.workflow_members, and answer the same way.

Every member of the project reads the list (a personal project has none; a disabled account only
an admin of the instance reads, marked `disabled`, R16: for anybody else its id answers
as an unknown one); an owner of the project (an admin of the instance is one of every
project) adds, changes and removes members. A lower role gets 403 with the project's sentence,
who does not see the project 404, and the last active owner of a team project stays (422). A new
member names exactly one of `user_id` and `group_id`. A workflow's grants are read by whoever sees
the workflow and changed by an owner of it; there is no last owner to keep."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import project_members, workflow_members
from ...models import User
from ..base import client_ip, get_db, require_user
from . import Body, listing

router = APIRouter(prefix="/api/v1")


class NewMember(Body):
    user_id: int | None = None
    group_id: int | None = None
    role: str


class MemberChanges(Body):
    role: str


def member_json(member: project_members.Member) -> dict[str, Any]:
    """A member as the API shows it: the id of its row (for PATCH and DELETE), "user" or "group",
    the user's or group's id, its name and the role; for an admin of the instance a person
    also says whether the account is `disabled` (R16: nobody else sees a disabled one)."""
    found = {"id": member.id, "kind": member.kind, "principal_id": member.principal_id, "name": member.name,
             "role": member.role}
    if member.disabled is not None:
        found["disabled"] = member.disabled
    return found


@router.get("/projects/{project_id}/members")
def list_members(project_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return listing([member_json(member) for member in project_members.list(db, user, project_id)])


@router.post("/projects/{project_id}/members", status_code=201)
def add_member(request: Request, project_id: int, body: NewMember, user: User = Depends(require_user),
               db: Session = Depends(get_db)) -> dict[str, Any]:
    member = project_members.add(db, user, project_id, user_id=body.user_id, group_id=body.group_id, role=body.role,
                                 ip=client_ip(request))
    db.commit()
    return member_json(member)


@router.patch("/projects/{project_id}/members/{member_id}")
def change_member(request: Request, project_id: int, member_id: int, body: MemberChanges,
                  user: User = Depends(require_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    member = project_members.change_role(db, user, project_id, member_id, body.role, ip=client_ip(request))
    db.commit()
    return member_json(member)


@router.delete("/projects/{project_id}/members/{member_id}", status_code=204)
def remove_member(request: Request, project_id: int, member_id: int, user: User = Depends(require_user),
                  db: Session = Depends(get_db)) -> Response:
    project_members.remove(db, user, project_id, member_id, ip=client_ip(request))
    db.commit()
    return Response(status_code=204)


@router.get("/workflows/{workflow_id}/members")
def list_workflow_members(workflow_id: int, user: User = Depends(require_user),
                          db: Session = Depends(get_db)) -> dict[str, Any]:
    return listing([member_json(member) for member in workflow_members.list(db, user, workflow_id)])


@router.post("/workflows/{workflow_id}/members", status_code=201)
def add_workflow_member(request: Request, workflow_id: int, body: NewMember, user: User = Depends(require_user),
                        db: Session = Depends(get_db)) -> dict[str, Any]:
    member = workflow_members.add(db, user, workflow_id, user_id=body.user_id, group_id=body.group_id,
                                  role=body.role, ip=client_ip(request))
    db.commit()
    return member_json(member)


@router.patch("/workflows/{workflow_id}/members/{member_id}")
def change_workflow_member(request: Request, workflow_id: int, member_id: int, body: MemberChanges,
                           user: User = Depends(require_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    member = workflow_members.change_role(db, user, workflow_id, member_id, body.role, ip=client_ip(request))
    db.commit()
    return member_json(member)


@router.delete("/workflows/{workflow_id}/members/{member_id}", status_code=204)
def remove_workflow_member(request: Request, workflow_id: int, member_id: int, user: User = Depends(require_user),
                           db: Session = Depends(get_db)) -> Response:
    workflow_members.remove(db, user, workflow_id, member_id, ip=client_ip(request))
    db.commit()
    return Response(status_code=204)
