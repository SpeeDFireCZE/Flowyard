# SPDX-License-Identifier: AGPL-3.0-or-later
"""The API of credentials (spec 2026-11-29-flowyard-credentials-design.md; plan 21, Task 6).

GET /api/v1/credentials and /credentials/{id} read a credential without its values (`set` says which are
set, by name, to one who may use it; a key with credentials:read reads the names of team projects'
credentials). POST, PATCH and DELETE, and the members, are a session's (a key changes nothing). A value
left empty in PATCH keeps the value it had. GET /api/v1/workflows/{id}/credentials?types=... gives the
editor the credentials the person may use for a step (by type)."""
from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import i18n, projects, roles, workflows
from ...credentials import access, runtime, service
from ...engine import StepFailed
from ...models import Credential, CredentialMember, Project, User
from ...secrets import connections
from ..credential_form import describe_kinds
from ..credentials import store_place
from ...principals import Viewer
from ..base import client_ip, get_db, require_principal, require_user
from . import Body, listing

log = logging.getLogger("flowyard.web")

router = APIRouter(prefix="/api/v1")


class NewCredential(Body):
    project: int
    name: str
    type: str
    production: dict[str, str]
    uat: dict[str, str] | None = None
    production_hosts: str = ""
    uat_hosts: str = ""
    uat_uses_production: bool = False
    workflow: int | None = None  # None: for the whole project (plan 25), as every credential made here was before
    store: int | None = None  # None: kept in Flowyard
    # environment -> field -> a secret of the vault (another environment refused: review of plan 25, M3)
    references: dict[Literal["production", "uat"], dict[str, str]] | None = None


class CredentialChanges(Body):
    name: str | None = None
    production: dict[str, str] | None = None
    uat: dict[str, str] | None = None
    clear_uat: bool = False
    production_hosts: str | None = None
    uat_hosts: str | None = None
    uat_uses_production: bool | None = None


class NewMember(Body):
    user_id: int | None = None
    group_id: int | None = None
    role: str


def _json(request: Request, db: Session, viewer: Viewer, credential: Credential) -> dict[str, Any]:
    if isinstance(viewer, User):
        return service.view(db, request.app.state.secret_box, viewer, credential)
    return {"id": credential.id, "name": credential.name, "type": credential.type, "project": credential.project_id,
            "production_hosts": access.parse_hosts(credential.production_hosts),
            "uat_hosts": access.parse_hosts(credential.uat_hosts), "uat_uses_production": credential.uat_uses_production,
            "set": None, "may_use": False, "may_manage": False, "store": service.store_name(db, credential),
            "workflow": credential.workflow_id}


def _member_json(row: CredentialMember) -> dict[str, Any]:
    return {"id": row.id, "user_id": row.user_id, "group_id": row.group_id, "role": row.role}


@router.get("/credentials")
def list_credentials(request: Request, viewer: Viewer = Depends(require_principal("credentials:read")),
                     db: Session = Depends(get_db)) -> dict[str, Any]:
    return listing([_json(request, db, viewer, one) for one in service.list_visible(db, viewer)])


@router.post("/credentials", status_code=201)
def create_credential(request: Request, body: NewCredential, user: User = Depends(require_user),
                      db: Session = Depends(get_db)) -> dict[str, Any]:
    made = service.create(db, user, request.app.state.secret_box, project_id=body.project, name=body.name,
                          type=body.type, production=body.production, uat=body.uat,
                          production_hosts=body.production_hosts, uat_hosts=body.uat_hosts,
                          uat_uses_production=body.uat_uses_production, for_whole_project=body.workflow is None,
                          workflow_id=body.workflow, store_id=body.store, references=body.references,
                          ip=client_ip(request))
    return _json(request, db, user, made)


@router.get("/credentials/{credential_id}")
def get_credential(request: Request, credential_id: int, viewer: Viewer = Depends(require_principal("credentials:read")),
                   db: Session = Depends(get_db)) -> dict[str, Any]:
    return _json(request, db, viewer, service.get_visible(db, viewer, credential_id))


@router.patch("/credentials/{credential_id}")
def change_credential(request: Request, credential_id: int, body: CredentialChanges, user: User = Depends(require_user),
                      db: Session = Depends(get_db)) -> dict[str, Any]:
    changed = service.update(db, user, request.app.state.secret_box, credential_id, name=body.name,
                             production=body.production, uat=body.uat, clear_uat=body.clear_uat,
                             production_hosts=body.production_hosts, uat_hosts=body.uat_hosts,
                             uat_uses_production=body.uat_uses_production, ip=client_ip(request))
    return _json(request, db, user, changed)


@router.delete("/credentials/{credential_id}", status_code=204)
def delete_credential(request: Request, credential_id: int, user: User = Depends(require_user),
                      db: Session = Depends(get_db)) -> Response:
    service.delete(db, user, credential_id, box=request.app.state.secret_box, ip=client_ip(request))
    return Response(status_code=204)


@router.get("/credentials/{credential_id}/members")
def credential_members(credential_id: int, user: User = Depends(require_user),
                       db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    credential = service.get_visible(db, user, credential_id)
    if not access.may_manage(db, user, credential):
        raise projects.NotFound()
    return [_member_json(row) for row in service.members(db, user, credential_id)]


@router.post("/credentials/{credential_id}/members", status_code=201)
def share_credential(request: Request, credential_id: int, body: NewMember, user: User = Depends(require_user),
                     db: Session = Depends(get_db)) -> dict[str, Any]:
    return _member_json(service.share(db, user, credential_id, user_id=body.user_id, group_id=body.group_id,
                                      role=body.role, ip=client_ip(request)))


@router.delete("/credentials/{credential_id}/members/{member_id}", status_code=204)
def unshare_credential(request: Request, credential_id: int, member_id: int, user: User = Depends(require_user),
                       db: Session = Depends(get_db)) -> Response:
    service.unshare(db, user, credential_id, member_id, ip=client_ip(request))
    return Response(status_code=204)


# for one who may not make a credential here: not even the default vault's name (security review of 7. 12., L2)
NO_PLACE = {"store_default": "", "store_default_name": "", "store_chosen": False}


def _place(db: Session, user: User) -> dict[str, Any]:
    """Where a new credential starts, and whether this person chooses (the owner, 7. 12.)."""
    found = store_place(db, user)
    return {key: found[key] for key in NO_PLACE}


@router.get("/workflows/{workflow_id}/credential-form")
def credential_form(workflow_id: int, types: str = Query("", max_length=200), user: User = Depends(require_user),
                    db: Session = Depends(get_db)) -> dict[str, Any]:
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
                       user: User = Depends(require_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    """For the editor's choice of a step's credential: what the person may use, of the types asked; an Akamai one
    with its API host, shown before a call's path (plan 71: an address, no secret)."""
    workflows.get_visible(db, user, workflow_id)
    wanted = {kind for kind in types.split(",") if kind}
    found = [one for one in service.list_visible(db, user)
             if access.may_use(db, user, one) and (not wanted or one.type in wanted)
             and one.workflow_id in (None, workflow_id)]  # one of another workflow is not offered (plan 24)
    names = {project_id: service.project_label(db, user, project_id) for project_id in {one.project_id for one in found}}
    choices = []
    for one in found:
        choice = {"id": one.id, "name": one.name, "type": one.type, "project": names[one.project_id]}
        if one.type == "akamai":
            choice["host"] = _api_host(db, request.app.state.secret_box, user, one.id, workflow_id)
        choices.append(choice)
    return {"choices": choices}


def _api_host(db: Session, box: Any, user: User, credential_id: int, workflow_id: int) -> str | None:
    """An Akamai credential's API host as a run in UAT (the editor's) would read it; None when it cannot be read (gone,
    a box or a vault that fails: the list still answers, review of plans 69-73)."""
    try:
        return str(runtime.values_for(db, box, user, "uat", credential_id, workflow_id).get("host") or "") or None
    except StepFailed:
        return None
    except Exception:  # noqa: BLE001 - the host is a help, never a reason to offer no credential
        log.warning("the host of Akamai credential %s could not be read", credential_id, exc_info=True)
        return None
