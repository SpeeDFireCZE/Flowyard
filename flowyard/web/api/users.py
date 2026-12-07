# SPDX-License-Identifier: AGPL-3.0-or-later
"""/api/v1/users: the directory of accounts and the changes the admins of the instance
make to them (design of users and API keys, R1-R3 and R16). The routes only call
flowyard.users_admin, which decides who may do what.

GET /api/v1/users is the directory: anybody signed in reads the id and name of every account,
for choosing the members of a project; an admin reads every detail, and everybody the
details of their own account (R16). An API key with the scope users:read reads the ids and names
only, also an admin's own key. Every change - POST, PATCH, DELETE - is for an
admin only: anybody else gets 403 {"error": "forbidden", "message": "You can't change this
account."} before the id is looked up. PATCH sets what its body names: `role`, `disabled`,
`password` (null or left out keeps them) and `api_keys_override` ("allow", "deny", or null: as
the groups say). The problems of every value come together in one 422, and then nothing changes.
Its answer is the account and what the changes did besides: how many of its sessions they ended
(`sessions_ended`, R3) and the team projects a disable left without an owner
(`projects_left_without_owner`, P2), as the page names them."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import users_admin
from ...models import User
from ...projects import Invalid
from ...principals import Viewer
from ..base import client_ip, get_db, require_principal, require_user, through_key
from . import Body, listing, timestamp

router = APIRouter(prefix="/api/v1")


class NewUser(Body):
    name: str
    email: str
    role: str = "member"
    password: str


class UserChanges(Body):
    """What a change sets. role, disabled and password: a key left out (or null) keeps the value;
    api_keys_override: null is a value (as the groups say), only a key left out keeps it."""

    role: str | None = None
    disabled: bool | None = None
    password: str | None = None
    api_keys_override: str | None = None


def user_json(entry: users_admin.UserRow | users_admin.Person) -> dict[str, Any]:
    """An account as the directory shows it: id and name for anybody (R16), every detail for who
    may read them."""
    if isinstance(entry, users_admin.Person):
        return {"id": entry.id, "name": entry.name}
    return {"id": entry.id, "name": entry.name, "email": entry.email, "instance_role": entry.instance_role,
            "auth_source": entry.auth_source, "disabled": entry.disabled,
            "last_login_at": timestamp(entry.last_login_at) if entry.last_login_at else None,
            "api_keys_override": entry.api_keys_override}


def _steps(db: Session, actor: User, user_id: int, body: UserChanges,
           ip: str) -> list[Callable[[], users_admin.Change]]:
    """The changes the body names, in the order they are made: the role last, so an admin who
    steps down still makes the others."""
    steps: list[Callable[[], users_admin.Change]] = []
    if "api_keys_override" in body.model_fields_set:
        steps.append(lambda: users_admin.set_api_keys_override(db, actor, user_id, body.api_keys_override, ip=ip))
    if body.password is not None:
        steps.append(lambda: users_admin.set_password(db, actor, user_id, body.password, ip=ip))
    if body.disabled is not None:
        change = users_admin.disable if body.disabled else users_admin.enable
        steps.append(lambda: change(db, actor, user_id, ip=ip))
    if body.role is not None:
        steps.append(lambda: users_admin.set_role(db, actor, user_id, body.role, ip=ip))
    return steps


@router.get("/users")
def list_users(request: Request, viewer: Viewer = Depends(require_principal("users:read")),
               db: Session = Depends(get_db)) -> dict[str, Any]:
    entries = users_admin.directory(db, viewer)
    if through_key(request):  # names only (R16)
        entries = [users_admin.Person(entry.id, entry.name) for entry in entries]
    return listing([user_json(entry) for entry in entries])


@router.post("/users", status_code=201)
def create_user(request: Request, body: NewUser, user: User = Depends(require_user),
                db: Session = Depends(get_db)) -> dict[str, Any]:
    """A local account with its first password (the user changes it in My account)."""
    created = users_admin.create(db, user, name=body.name, email=body.email, role=body.role, password=body.password,
                                 ip=client_ip(request))
    db.commit()
    return user_json(users_admin.user_row(created))


@router.patch("/users/{user_id}")
def change_user(request: Request, user_id: int, body: UserChanges, user: User = Depends(require_user),
                db: Session = Depends(get_db)) -> dict[str, Any]:
    users_admin.get_user(db, user, user_id)  # only an admin, before anything (also for an empty body)
    problems, done = [], []
    for step in _steps(db, user, user_id, body, client_ip(request)):
        try:
            done.append(step())
        except Invalid as refused:  # the next values are still checked; nothing is committed
            problems += refused.problems
    if problems:
        raise Invalid(problems)
    db.commit()
    # Read without the check again: stepping down (a role) may have made the actor a member.
    changed = db.get(User, user_id)
    return {**user_json(users_admin.user_row(changed)),
            "sessions_ended": sum(change.sessions_ended for change in done),
            "projects_left_without_owner": [name for change in done for name in change.left_without_owner]}


@router.delete("/users/{user_id}", status_code=204)
def delete_user(request: Request, user_id: int, user: User = Depends(require_user),
                db: Session = Depends(get_db)) -> Response:
    users_admin.delete(db, user, user_id, ip=client_ip(request))
    db.commit()
    return Response(status_code=204)
