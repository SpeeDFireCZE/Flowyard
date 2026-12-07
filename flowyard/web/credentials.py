# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pages of credentials (spec 2026-11-29-flowyard-credentials-design.md; plan 21, Task 5): every
credential one reads (/credentials: by project; New credential for an editor of a project), and one
credential (/credentials/{id}: its hosts, which values are set, by name, for one who may use it; Edit,
Sharing and Delete for one who manages it). No page holds a value: a field of a value is always empty,
and left empty it keeps the value it had. Each form goes back with a toast; a refused one shows its
problems at its fields with its dialog open."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import i18n, instance_settings, projects, roles
from ..credentials import access, places, service
from ..secrets import connections, keys, placing
from ..secrets.base import StoreFailed
from ..i18n_keys import N_
from ..models import Group, Project, SecretStore, User, Workflow
from .base import client_ip, get_db, render, require_csrf, require_user
from .credential_form import (AS_IT_IS, FIELD_HINTS, FIELD_NAMES, HOSTS_OF, TYPE_NAMES,
                              VALUE_FIELDS, choice_list as _choice_list)
from .forms import Problem, opened_dialog, problems_of
from .members import _choices, chosen_member

router = APIRouter()

ROLE_NAMES = {"user": N_("User: uses it without seeing it"), "owner": N_("Owner: manages it too")}
# The domain's fields -> the form's fields
FIELDS = {"name": "name", "type": "type", "project": "project", "workflow": "workflow", "production_hosts": "production_hosts",
          "uat_hosts": "uat_hosts", "role": "role", "user_id": "member", "group_id": "member",
          **{f"{environment}.{name}": f"{environment}_{name}" for environment in ("production", "uat")
             for name in VALUE_FIELDS}}


def _values(form: Any, environment: str, kind: str) -> dict[str, Any]:
    """The values a form sends; a box ticked to remove one is service.CLEAR. Of a list sent more than once (New
    without JavaScript sends every kind's own), the one that fits the kind."""
    found: dict[str, Any] = {}
    for name in VALUE_FIELDS:
        if form.get(f"{environment}_{name}__clear") == "on":
            found[name] = service.CLEAR
            continue
        sent = [str(value) for value in form.getlist(f"{environment}_{name}") if str(value)]
        fits = [value for value in sent if value.lower() in service.CHOICES.get((kind, name), ())]
        found[name] = (fits or sent or [""])[0]
    return found


def _id_of(text: str) -> int | None:
    """A form's or address's id: digits that fit a database id, else None."""
    return int(text) if text.isdigit() and len(text) < 19 else None


def _editable_workflows(db: Session, user: User, project_ids: list[int]) -> list[tuple[str, str, str]]:
    """(id, name, project id) of the workflows of these projects the person may edit: a credential of one
    workflow (plan 24) is one of them."""
    found = []
    for workflow in db.scalars(select(Workflow).where(Workflow.project_id.in_(project_ids), Workflow.deleted_at.is_(None))
                               .order_by(Workflow.name_key, Workflow.id)):
        if roles.at_least(roles.workflow_role(db, user, workflow), "editor"):
            found.append((str(workflow.id), workflow.name, str(workflow.project_id)))
    return found


def _may_edit(db: Session, user: User, workflow: Workflow) -> bool:
    """Whether the person may edit the workflow, as _editable_workflows finds it in its project."""
    return any(one[0] == str(workflow.id) for one in _editable_workflows(db, user, [workflow.project_id]))


def _used_in(db: Session, credential: Any) -> str:
    """Where a credential is used: its project, or its one workflow (plan 24)."""
    if credential.workflow_id is None:
        return i18n.translate(N_("For the whole project"))
    workflow = db.get(Workflow, credential.workflow_id)
    return i18n.translate(N_("Only for the workflow {name}")).format(name=workflow.name if workflow is not None else "")


def _stores(db: Session) -> list[tuple[str, str]]:
    """Where a credential may keep its values: Flowyard, and each connection (plan 24)."""
    return [("", "Flowyard"), *((str(store.id), store.name) for store in connections.list_stores(db))]


def store_place(db: Session, user: User) -> dict[str, Any]:
    """Where a new credential starts (the admin's place) and whether this person chooses (the owner, 7. 12.); an admin
    of the instance chooses always and moves credentials from the list."""
    default = instance_settings.credential_store_default(db)
    store = db.get(SecretStore, default) if default is not None else None
    return {"store_default": str(default or ""), "store_default_name": store.name if store is not None else "Flowyard",
            "store_chosen": places.chooses(db, user),
            "may_move": projects.is_admin(user)}


def _store_of(form: Any) -> int | None:
    return _id_of(str(form.get("store") or ""))


def _references(form: Any) -> dict[str, dict[str, str]]:
    """The secrets chosen in the vault for the secret fields (environment -> field -> ref)."""
    return {environment: {field: str(form.get(f"{environment}_{field}__ref"))
                          for field in placing.REFERABLE if form.get(f"{environment}_{field}__ref")}
            for environment in ("production", "uat")}


def _sources(credential: Any, shown: dict[str, Any]) -> dict[str, list[str]] | None:
    """The values set with where each comes from (a vault: kept there, or a secret referenced)."""
    if shown["set"] is None:
        return None
    found: dict[str, list[str]] = {}
    for environment, names in shown["set"].items():
        refs = ((credential.refs or {}).get(environment)) or {}
        found[environment] = [_source(credential, refs, name) for name in names]
    return found


def _source(credential: Any, refs: dict[str, Any], name: str) -> str:
    """One value set, with where it comes from when a vault holds it."""
    if credential.store_id is None or name not in refs:
        return name
    if refs[name].get("own"):
        return i18n.translate(N_("{field} (kept in the vault)")).format(field=name)
    return i18n.translate(N_("{field} (from the vault: {ref})")).format(field=name, ref=refs[name].get("ref"))


def _scope(form: Any) -> dict[str, Any]:
    """The checkbox For the whole project and the workflow, as the service takes them."""
    workflow = str(form.get("workflow") or "")
    return {"for_whole_project": form.get("whole_project") == "on",
            "workflow_id": _id_of(workflow)}


def _begun(values: dict[str, Any], kind: str) -> bool:
    """Values typed (a choice of a list alone is none: New always sends one)."""
    return any(value for name, value in values.items() if (kind, name) not in service.CHOICES)


def _creatable(db: Session, user: User) -> list[Project]:
    return [project for project in projects.visible_projects(db, user)
            if roles.at_least(roles.effective_role(db, user, project), "editor")]


def list_page(request: Request, db: Session, user: User, *, problems: list[Problem] | None = None,
              typed: dict[str, Any] | None = None, status_code: int = 200, open_form: str | None = None) -> Response:
    """The credentials; after a refusal the dialog it came from open (`open_form`, else New credential's)."""
    found = service.list_visible(db, user)
    names = {store.id: store.name for store in connections.list_stores(db)}
    labels = {project.id: projects.label(project, user) for project in projects.visible_projects(
        db, user, include_others_personal=True)}
    rows = [{"id": one.id, "name": one.name, "type": TYPE_NAMES.get(one.type, one.type),
             "project": labels.get(one.project_id, ""),
             "hosts": len(access.parse_hosts(one.production_hosts)) if one.type in HOSTS_OF else None,
             "store": names.get(one.store_id, "Flowyard"), "store_id": str(one.store_id or "")}
            for one in found]
    creatable = _creatable(db, user)
    workflows = _editable_workflows(db, user, [project.id for project in creatable])
    return render(request, "credentials.html", {
        "section": "credentials", "rows": rows, "problems": problems or [], "typed": typed or {},
        "projects": [(str(project.id), projects.label(project, user)) for project in creatable],
        "workflows": [(one[0], one[1]) for one in workflows], "workflow_projects": {one[0]: one[2] for one in workflows},
        "stores": _stores(db), "referable": placing.REFERABLE, **store_place(db, user),
        "types": [(kind, i18n.translate(label)) for kind, label in TYPE_NAMES.items()],
        "value_fields_all": [(name, i18n.translate(FIELD_NAMES[name])) for name in VALUE_FIELDS],
        "hints": {name: i18n.translate(hint) for name, hint in FIELD_HINTS.items()}, "hosts_of": " ".join(HOSTS_OF),
        "value_types": {name: [kind for kind, names in service.FIELDS.items() if name in names] for name in VALUE_FIELDS},
        "choices": {name: [(kind, _choice_list(kind, name)) for kind, field in service.CHOICES if field == name]
                    for name in {field for _kind, field in service.CHOICES}},
        "open_form": open_form or ("new" if problems else None)}, status_code=status_code)


def one_page(request: Request, db: Session, user: User, credential_id: int, *, problems: list[Problem] | None = None,
             open_form: str | None = None, status_code: int = 200) -> Response:
    credential = service.get_visible(db, user, credential_id)
    shown = service.view(db, request.app.state.secret_box, user, credential)
    project = db.get(Project, credential.project_id)
    taken = set()
    members = []
    if shown["may_manage"]:
        for row in service.members(db, user, credential.id):
            kind, who = ("user", db.get(User, row.user_id)) if row.user_id else ("group", None)
            name = who.name if who is not None else _group_name(db, row.group_id)
            taken.add((kind, row.user_id or row.group_id))
            members.append({"id": row.id, "name": name, "role": ROLE_NAMES.get(row.role, row.role)})
    people, teams = _choices(db, user, taken) if shown["may_manage"] else ([], [])
    return render(request, "credential.html", {
        "section": "credentials", "credential": credential, "shown": shown,
        "project": service.project_label(db, user, project.id),
        "type_name": TYPE_NAMES.get(credential.type, credential.type),
        "fields": [(name, i18n.translate(FIELD_NAMES[name])) for name in service.FIELDS.get(credential.type, ())],
        "hints": {name: i18n.translate(hint) for name, hint in FIELD_HINTS.items()},
        "choices": {name: [("", i18n.translate(AS_IT_IS)), *_choice_list(kind, name)] for kind, name in service.CHOICES
                    if kind == credential.type},
        "clearable": {environment: [name for name in (shown["set"] or {}).get(environment, ())
                                    if name in service.OPTIONAL.get(credential.type, ())]
                      for environment in ("production", "uat")} if shown["set"] is not None else {},
        "sent_to_hosts": credential.type in HOSTS_OF,
        "workflows": [(one[0], one[1]) for one in _editable_workflows(db, user, [credential.project_id])]
        if shown["may_manage"] else [],
        "used_in": _used_in(db, credential),
        "stores": _stores(db), "referable": placing.REFERABLE, "sources": _sources(credential, shown),
        **store_place(db, user),
        "store_name": service.store_name(db, credential) or "Flowyard",
        "current_refs": {environment: {field: ref.get("ref") for field, ref in found.items() if not ref.get("own")}
                         for environment, found in (credential.refs or {}).items()
                         if not environment.startswith("_")} if shown["may_manage"] else {},
        "named_by": service.named_by(db, credential.id) if shown["may_manage"] else None,
        "members": members, "people": people, "teams": teams,
        "roles": [(role, i18n.translate(label)) for role, label in ROLE_NAMES.items()],
        "oauth": _oauth(db, credential, shown, request),
        "problems": problems or [], "open_form": open_form}, status_code=status_code)


def _oauth(db: Session, credential: Any, shown: dict[str, Any], request: Request) -> dict[str, Any] | None:
    """An OAuth2 credential's connection per environment (plan 45): who connected it, until when; never a token."""
    if credential.type != "oauth2":
        return None
    from ..credentials import oauth2

    zone = instance_settings.time_zone(db)
    found = oauth2.status(db, credential)
    when = (lambda moment: moment.astimezone(zone).strftime("%Y-%m-%d %H:%M") if moment else "")
    return {"refused": request.query_params.get("oauth") == "refused", "may_connect": shown["may_manage"],
            "environments": [{"name": name, "connected": name in found,
                              "at": when(found.get(name, {}).get("connected_at")), "by": found.get(name, {}).get("by", ""),
                              "until": when(found.get(name, {}).get("expires_at"))}
                             for name in ("production", "uat")]}


def _group_name(db: Session, group_id: int | None) -> str:
    group = db.get(Group, group_id) if group_id else None
    return group.name if group is not None else ""


@router.get("/credentials")
def credentials(request: Request, workflow: str = "", user: User = Depends(require_user),
                db: Session = Depends(get_db)) -> Response:
    """?workflow=<id> (the step window's New credential, plan 24): that workflow chosen, with its project."""
    typed: dict[str, Any] = {}
    workflow_id = _id_of(workflow)
    chosen = db.get(Workflow, workflow_id) if workflow_id is not None else None
    if chosen is not None and chosen.deleted_at is None and _may_edit(db, user, chosen):
        typed = {"workflow": str(chosen.id), "project": str(chosen.project_id)}
    return list_page(request, db, user, typed=typed)


@router.get("/credentials/secrets")
def vault_secrets(request: Request, store: int, project: int, workflow: str = "", user: User = Depends(require_user),
                  db: Session = Depends(get_db)) -> Response:
    """The secrets a credential of this project (or of its one workflow) may take from a connection: their
    names, never a value; for an editor of the project (plan 24)."""
    found = projects.get_visible(db, user, project)
    if not access.may_take_secrets(db, user, found):  # an admin's override takes no secret
        raise projects.NotFound()
    allowed = {keys.existing(db, found)}  # a GET makes no key: none yet, no secret carries it
    workflow_id = _id_of(workflow)
    chosen = db.get(Workflow, workflow_id) if workflow_id is not None else None
    if chosen is not None and chosen.project_id == found.id and _may_edit(db, user, chosen):
        allowed.add(keys.existing(db, chosen))
    allowed.discard(None)
    if not allowed:
        return JSONResponse({"production": [], "uat": []})
    client = connections.client(request.app.state.secret_box, connections.get(db, store))
    try:  # only the secrets of these keys are read (Vault: their data's names)
        listed = {environment: sorted(secret.ref for secret in client.list(environment, wanted=allowed))
                  for environment in ("production", "uat")}
    except StoreFailed as failed:
        return JSONResponse({"error": i18n.translate(failed.message).format(**failed.values)})
    return JSONResponse(listed)


@router.get("/credentials/{credential_id}")
def credential(request: Request, credential_id: int, user: User = Depends(require_user),
               db: Session = Depends(get_db)) -> Response:
    return one_page(request, db, user, credential_id)


@router.post("/credentials")
async def create(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_user),
                 db: Session = Depends(get_db)) -> Response:
    form = await request.form()
    project = str(form.get("project") or "")
    typed = {key: str(form.get(key) or "") for key in ("name", "type", "project", "production_hosts", "uat_hosts",
                                                       "workflow", "whole_project", "store")}
    kind = typed["type"]
    try:
        uat = _values(form, "uat", kind)
        made = service.create(db, user, request.app.state.secret_box,
                              project_id=int(project) if project.isdigit() else 0, name=str(form.get("name") or ""),
                              type=kind, production=_values(form, "production", kind),
                              uat=uat if _begun(uat, kind) else None,
                              production_hosts=str(form.get("production_hosts") or ""),
                              uat_hosts=str(form.get("uat_hosts") or ""),
                              uat_uses_production=form.get("uat_uses_production") == "on", **_scope(form),
                              store_id=_store_of(form), references=_references(form), ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        return list_page(request, db, user, problems=problems_of(refused, FIELDS), typed=typed, status_code=422)
    db.commit()
    return RedirectResponse(f"/credentials/{made.id}?saved=credential_created", status_code=303)


@router.post("/credentials/{credential_id}")
async def update(request: Request, credential_id: int, _csrf: None = Depends(require_csrf),
                 user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    form = await request.form()
    kind = service.get_visible(db, user, credential_id).type
    try:
        changed = service.update(db, user, request.app.state.secret_box, credential_id, name=str(form.get("name") or ""),
                       production=_values(form, "production", kind), uat=_values(form, "uat", kind),
                       clear_uat=form.get("clear_uat") == "on",
                       production_hosts=str(form.get("production_hosts") or ""),
                       uat_hosts=str(form.get("uat_hosts") or ""),
                       uat_uses_production=form.get("uat_uses_production") == "on", **_scope(form),
                       store_id=_store_of(form) if "store" in form else service.KEEP, references=_references(form),
                       ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        return one_page(request, db, user, credential_id, problems=problems_of(refused, FIELDS), open_form="edit",
                        status_code=422)
    db.commit()
    code = "credential_saved_left_in_vault" if getattr(changed, "left_in_vault", None) else "credential_saved"
    return RedirectResponse(f"/credentials/{credential_id}?saved={code}", status_code=303)


@router.post("/credentials/{credential_id}/move")
async def move(request: Request, credential_id: int, _csrf: None = Depends(require_csrf),
               user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """An admin of the instance moves a credential's values to another place, from the list (the owner, 7. 12.)."""
    form = await request.form()
    try:
        moved = places.move(db, user, request.app.state.secret_box, credential_id, _store_of(form),
                             ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        # the reason in the Move dialog it came from, open again (review of 7. 12.)
        problems = [Problem(one.message, "move-store" if one.field == "store" else one.field, one.values)
                    for one in problems_of(refused, FIELDS)]
        return list_page(request, db, user, problems=problems, status_code=422,
                         open_form=opened_dialog(f"move-{credential_id}", problems))
    db.commit()
    code = "credential_moved_left_in_vault" if getattr(moved, "left_in_vault", None) else "credential_moved"
    return RedirectResponse(f"/credentials?saved={code}", status_code=303)


@router.post("/credentials/{credential_id}/delete")
async def delete(request: Request, credential_id: int, _csrf: None = Depends(require_csrf),
                 user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    form = await request.form()
    try:
        service.delete(db, user, credential_id, box=request.app.state.secret_box,
                       even_if_vault_fails=form.get("even_if_vault_fails") == "on", ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        return one_page(request, db, user, credential_id, problems=problems_of(refused, FIELDS), open_form="delete",
                        status_code=422)
    db.commit()
    return RedirectResponse("/credentials?saved=credential_deleted", status_code=303)


@router.post("/credentials/{credential_id}/members")
async def share(request: Request, credential_id: int, _csrf: None = Depends(require_csrf),
                user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    form = await request.form()
    try:
        service.share(db, user, credential_id, **chosen_member(str(form.get("member") or "")),
                      role=str(form.get("role") or ""), ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        return one_page(request, db, user, credential_id, problems=problems_of(refused, FIELDS), open_form="sharing",
                        status_code=422)
    db.commit()
    return RedirectResponse(f"/credentials/{credential_id}?saved=credential_shared#sharing", status_code=303)


@router.post("/credentials/{credential_id}/members/{member_id}/remove")
def unshare(request: Request, credential_id: int, member_id: int, _csrf: None = Depends(require_csrf),
            user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    service.unshare(db, user, credential_id, member_id, ip=client_ip(request))
    db.commit()
    return RedirectResponse(f"/credentials/{credential_id}?saved=credential_unshared#sharing", status_code=303)
