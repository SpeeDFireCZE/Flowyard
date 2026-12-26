# SPDX-License-Identifier: AGPL-3.0-or-later
"""The API of credentials (spec 2026-11-29-flowyard-credentials-design.md; plan 21, Task 6).

GET /api/v1/credentials and /credentials/{id} read a credential without its values (`set` says which are
set, by name, to one who may use it; a key with credentials:read reads the names of team projects'
credentials). POST, PATCH and DELETE, and the members, are a session's (a key changes nothing). A value
left empty in PATCH keeps the value it had. GET /api/v1/workflows/{id}/credentials?types=... gives the
editor the credentials the person may use for a step (by type)."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Literal

from fastapi import Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import i18n, projects, roles, workflows
from ...credentials import access, runtime, service, sharing
from ...engine import StepFailed
from ...models import CredentialMember, Project, User
from ...secrets import connections
from ..credential_form import describe_kinds
from ..credentials import store_place
from ...principals import Viewer
from ..asking import ASKS
from ..base import DB, client_ip, require_principal, require_user
from . import Body, Texts, listing, routes

log = logging.getLogger("flowyard.web")

router = routes()


class NewCredential(Body):
    project: int
    name: str
    type: str
    production: Texts
    uat: Texts | None = None
    production_hosts: str = ""
    uat_hosts: str = ""
    uat_uses_production: bool = False
    workflow: int | None = None  # None: for the whole project (plan 25), as every credential made here was before
    store: int | None = None  # None: kept in Flowyard
    # environment -> field -> a secret of the vault (another environment refused: review of plan 25, M3)
    references: dict[Literal["production", "uat"], Texts] | None = None


class CredentialChanges(Body):
    name: str | None = None
    production: Texts | None = None
    uat: Texts | None = None
    clear_uat: bool = False
    production_hosts: str | None = None
    uat_hosts: str | None = None
    uat_uses_production: bool | None = None


class NewMember(Body):
    user_id: int | None = None
    group_id: int | None = None
    role: str


def _member_json(row: CredentialMember) -> dict[str, Any]:
    return {"id": row.id, "user_id": row.user_id, "group_id": row.group_id, "role": row.role}


@router.get("/credentials")
def list_credentials(request: Request, viewer: Viewer = Depends(require_principal("credentials:read")),
                     db: Session = DB) -> dict[str, Any]:
    return listing(service.views(db, request.app.state.secret_box, viewer, service.list_visible(db, viewer)))


@router.post("/credentials", status_code=201)
def create_credential(request: Request, body: NewCredential, user: User = Depends(require_user),
                      _asks: None = ASKS, db: Session = DB) -> dict[str, Any]:
    made = service.create(db, user, request.app.state.secret_box, project_id=body.project, name=body.name,
                          type=body.type, production=body.production, uat=body.uat,
                          production_hosts=body.production_hosts, uat_hosts=body.uat_hosts,
                          uat_uses_production=body.uat_uses_production, for_whole_project=body.workflow is None,
                          workflow_id=body.workflow, store_id=body.store, references=body.references,
                          ip=client_ip(request))
    return service.view(db, request.app.state.secret_box, user, made)


@router.get("/credentials/{credential_id}")
def get_credential(request: Request, credential_id: int, viewer: Viewer = Depends(require_principal("credentials:read")),
                   db: Session = DB) -> dict[str, Any]:
    return service.view(db, request.app.state.secret_box, viewer, service.get_visible(db, viewer, credential_id))


@router.patch("/credentials/{credential_id}")
def change_credential(request: Request, credential_id: int, body: CredentialChanges, user: User = Depends(require_user),
                      _asks: None = ASKS, db: Session = DB) -> dict[str, Any]:
    changed = service.update(db, user, request.app.state.secret_box, credential_id, name=body.name,
                             production=body.production, uat=body.uat, clear_uat=body.clear_uat,
                             production_hosts=body.production_hosts, uat_hosts=body.uat_hosts,
                             uat_uses_production=body.uat_uses_production, ip=client_ip(request))
    return service.view(db, request.app.state.secret_box, user, changed)


@router.delete("/credentials/{credential_id}", status_code=204)
def delete_credential(request: Request, credential_id: int, user: User = Depends(require_user),
                      _asks: None = ASKS, db: Session = DB) -> Response:
    service.delete(db, user, credential_id, box=request.app.state.secret_box, ip=client_ip(request))
    return Response(status_code=204)


@router.get("/credentials/{credential_id}/members")
def credential_members(credential_id: int, user: User = Depends(require_user),
                       db: Session = DB) -> list[dict[str, Any]]:
    credential = service.get_visible(db, user, credential_id)
    if not access.may_manage(db, user, credential):
        raise projects.NotFound()
    return [_member_json(row) for row in sharing.members(db, user, credential_id)]


@router.post("/credentials/{credential_id}/members", status_code=201)
def share_credential(request: Request, credential_id: int, body: NewMember, user: User = Depends(require_user),
                     db: Session = DB) -> dict[str, Any]:
    return _member_json(sharing.share(db, user, credential_id, user_id=body.user_id, group_id=body.group_id,
                                      role=body.role, ip=client_ip(request)))


@router.delete("/credentials/{credential_id}/members/{member_id}", status_code=204)
def unshare_credential(request: Request, credential_id: int, member_id: int, user: User = Depends(require_user),
                       db: Session = DB) -> Response:
    sharing.unshare(db, user, credential_id, member_id, ip=client_ip(request))
    return Response(status_code=204)


# for one who may not make a credential here: not even the default vault's name (security review of 7. 12., L2)
NO_PLACE = {"store_default": "", "store_default_name": "", "store_chosen": False}


def _place(db: Session, user: User) -> dict[str, Any]:
    """Where a new credential starts, and whether this person chooses (the owner, 7. 12.)."""
    found = store_place(db, user)
    return {key: found[key] for key in NO_PLACE}


@router.get("/workflows/{workflow_id}/credential-form")
def credential_form(workflow_id: int, types: str = Query("", max_length=200), user: User = Depends(require_user),
                    db: Session = DB) -> dict[str, Any]:
    """The editor's window of a new credential for a step's slot (plan 25): the kinds the slot takes, the
    workflow and its project, the connected vaults, and whether the person may make one there (and why not)."""
    workflow = workflows.get_visible(db, user, workflow_id)
    project = db.get(Project, workflow.project_id)
    may_create = roles.at_least(roles.effective_role(db, user, project), "editor")
    return {"may_create": may_create, "reason": None if may_create else i18n.translate(service.MAY_NOT_CREATE),
            "project": {"id": project.id, "name": projects.label(project, user)},
            "workflow": {"id": workflow.id, "name": workflow.name},
            "kinds": describe_kinds(kind for kind in types.split(",") if kind),
            # the connected vaults only for one who may make a credential here (review of plan 25, M2)
            "stores": [{"id": store.id, "name": store.name} for store in connections.list_stores(db)] if may_create
            else [], **(_place(db, user) if may_create else NO_PLACE)}


@router.get("/workflows/{workflow_id}/credentials")
def usable_credentials(request: Request, workflow_id: int, types: str = Query("", max_length=200),
                       user: User = Depends(require_user), db: Session = DB) -> dict[str, Any]:
    """For the editor's choice of a step's credential: what the person may use, of the types asked; an Akamai one
    with its API host, shown before a call's path (plan 71: an address, no secret)."""
    workflows.get_visible(db, user, workflow_id)
    wanted = {kind for kind in types.split(",") if kind}
    found = [one for one in service.list_visible(db, user) if (not wanted or one.type in wanted)
             and one.workflow_id in (None, workflow_id)]  # one of another workflow is not offered (plan 24)
    rights = access.rights(db, user, found)
    found = [one for one in found if rights[one.id][0]]
    names = {project.id: projects.label(project, user) for project in projects.visible_projects(
        db, user, include_others_personal=True)}  # of one it is only shared with: none (service.project_label)
    choices = [{"id": one.id, "name": one.name, "type": one.type, "project": names.get(one.project_id, "")} for one in found]
    # an Akamai credential's API host, read as a run in UAT (the editor's) would
    readers = {one.id: _or_none(one.id, lambda: runtime.reader(db, request.app.state.secret_box, user, "uat", one.id,
                                                               workflow_id))
               for one in found if one.type == "akamai"}
    db.commit()  # nothing of the database is held while a vault is asked
    hosts = {number: read and _or_none(number, lambda: str(read().get("host") or "") or None)
             for number, read in readers.items()}
    return {"choices": [{**one, "host": hosts[one["id"]]} if one["id"] in hosts else one for one in choices]}


def _or_none(credential_id: int, ask: Callable[[], Any]) -> Any:
    """What `ask` says of an Akamai credential; None when it cannot be read (gone, a box or a vault that fails): the host
    is a help, never a reason to offer no credential (review of plans 69-73)."""
    try:
        return ask()
    except StepFailed:
        return None
    except Exception:  # noqa: BLE001
        log.warning("the host of Akamai credential %s could not be read", credential_id, exc_info=True)
        return None
