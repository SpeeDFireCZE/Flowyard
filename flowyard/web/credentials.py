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
from sqlalchemy.orm import Session, joinedload
from starlette.datastructures import FormData

from .. import i18n, instance_settings, projects, roles, workflows
from ..credentials import access, kinds, oauth2, places, service, sharing
from ..i18n_keys import N_
from ..models import CREDENTIAL_ENVIRONMENTS, Group, Project, SecretStore, User, Workflow
from ..secrets import connections, keys, placing
from ..secrets.base import StoreFailed, words
from .asking import ASKS
from .base import DB, client_ip, posted, render, require_csrf, require_user
from .credential_form import (AS_IT_IS, FIELD_HINTS, FIELD_NAMES, HOSTS_OF, KIND_HINTS, TYPE_NAMES, VALUE_FIELDS, choice_list,
                              hint_of)
from .forms import Problem, opened_dialog, problems_of
from .members import _choices, chosen_member
from .overview import exact_time, number, project_choices, project_options

router = APIRouter()

CUT = N_("The vault holds more secrets than are listed here: keep those of Flowyard in a folder of their own.")
ROLE_NAMES = {"user": N_("User: uses it without seeing it"), "owner": N_("Owner: manages it too")}
# The domain's fields the forms call otherwise
FIELDS = {"user_id": "member", "group_id": "member",
          **{f"{environment}.{name}": f"{environment}_{name}" for environment in CREDENTIAL_ENVIRONMENTS
             for name in VALUE_FIELDS}}
TICKS = ("uat_uses_production", "clear_uat", "whole_project")
# What a refused form gives back of the values, by the field's name: a list's choice, a box that removes one, a secret of
# the vault by its name; never a value somebody typed
CHOSEN = frozenset(f"{environment}_{name}" for environment in CREDENTIAL_ENVIRONMENTS for name in (
    *(name for _kind, name in kinds.CHOICES), *(f"{name}__clear" for name in VALUE_FIELDS),
    *(f"{name}__ref" for name in kinds.SECRET_FIELDS)))


def _values(form: Any, environment: str, kind: str) -> dict[str, Any]:
    """The values a form sends for the kind (New without JavaScript sends every kind's fields); a box ticked to remove
    one is kinds.CLEAR. Of a list sent more than once, the one that fits the kind."""
    found: dict[str, Any] = {}
    for name in kinds.FIELDS.get(kind, ()):
        if form.get(f"{environment}_{name}__clear") == "on":
            found[name] = kinds.CLEAR
            continue
        sent = [str(value) for value in form.getlist(f"{environment}_{name}") if str(value)]
        fits = [value for value in sent if value.lower() in kinds.CHOICES.get((kind, name), ())]
        found[name] = (fits or sent or [""])[0]
    return found


def _typed(form: Any) -> dict[str, Any]:
    """What a refused form shows again: everything but the values, and which boxes were ticked."""
    return {**{key: str(form.get(key) or "") for key in ("name", "type", "project", "production_hosts", "uat_hosts",
                                                         "workflow", "store")},
            **{tick: form.get(tick) == "on" for tick in TICKS},
            "chosen": {name: str(value) for name, value in form.items() if isinstance(value, str) and name in CHOSEN}}


def _editable_workflows(db: Session, user: User, project_ids: list[int]) -> list[tuple[str, str, str]]:
    """(id, name, project id) of the workflows of these projects the person may edit: a credential of one
    workflow (plan 24) is one of them."""
    found = list(db.scalars(select(Workflow).where(Workflow.project_id.in_(project_ids), Workflow.deleted_at.is_(None))
                            .options(joinedload(Workflow.project)).order_by(Workflow.name_key, Workflow.id)))
    held = roles.workflow_roles(db, user, found)
    return [(str(one.id), one.name, str(one.project_id)) for one in found if roles.at_least(held[one.id], "editor")]


def _may_edit(db: Session, user: User, workflow: Workflow | None) -> bool:
    return workflow is not None and workflow.deleted_at is None \
        and roles.at_least(roles.workflow_role(db, user, workflow), "editor")


def _used_in(db: Session, user: User, credential: Any) -> str:
    """Where a credential is used: its project, or its one workflow (plan 24), named only for one who sees it."""
    if credential.workflow_id is None:
        return i18n.translate(N_("For the whole project"))
    try:
        name = workflows.get_visible(db, user, credential.workflow_id).name
    except projects.NotFound:
        return i18n.translate(N_("Only for one workflow"))
    return i18n.translate_with(N_("Only for the workflow {name}"), None, name=name)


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
    return number(str(form.get("store") or ""))


def _references(form: Any) -> dict[str, dict[str, str]]:
    """The secrets chosen in the vault for the secret fields (environment -> field -> ref)."""
    return {environment: {field: str(form.get(f"{environment}_{field}__ref"))
                          for field in kinds.SECRET_FIELDS if form.get(f"{environment}_{field}__ref")}
            for environment in CREDENTIAL_ENVIRONMENTS}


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
        return i18n.translate_with(N_("{field} (kept in the vault)"), None, field=name)
    return i18n.translate_with(N_("{field} (from the vault: {ref})"), None, field=name, ref=refs[name].get("ref"))


def _scope(form: Any) -> dict[str, Any]:
    """The checkbox For the whole project and the workflow, as the service takes them."""
    return {"for_whole_project": form.get("whole_project") == "on",
            "workflow_id": number(str(form.get("workflow") or ""))}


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
    creatable = project_choices(db, user)
    workflows = _editable_workflows(db, user, [project.id for project in creatable])
    return render(request, "credentials.html", {
        "section": "credentials", "rows": rows, "problems": problems or [], "typed": typed or {},
        "projects": project_options(creatable, user),
        "workflows": [(one[0], one[1]) for one in workflows], "workflow_projects": {one[0]: one[2] for one in workflows},
        "stores": _stores(db), "referable": kinds.SECRET_FIELDS, **store_place(db, user),
        "types": [(kind, i18n.translate(label)) for kind, label in TYPE_NAMES.items()],
        "value_fields_all": [(name, i18n.translate(FIELD_NAMES[name])) for name in VALUE_FIELDS],
        "hints": {name: i18n.translate(hint) for name, hint in FIELD_HINTS.items()}, "hosts_of": " ".join(HOSTS_OF),
        "kind_hints": {name: [(kind, i18n.translate(TYPE_NAMES[kind]), hint_of(kind, name)) for kind, field in KIND_HINTS if field == name]
                       for _kind, name in KIND_HINTS},
        "value_types": {name: [kind for kind, names in kinds.FIELDS.items() if name in names] for name in VALUE_FIELDS},
        "choices": {name: [(kind, choice_list(kind, name)) for kind, field in kinds.CHOICES if field == name]
                    for name in {field for _kind, field in kinds.CHOICES}},
        "open_form": open_form or ("new" if problems else None)}, status_code=status_code)


def one_page(request: Request, db: Session, user: User, credential_id: int, *, problems: list[Problem] | None = None,
             open_form: str | None = None, typed: dict[str, Any] | None = None, status_code: int = 200,
             typed_member: dict[str, str] | None = None, left_in_vault: bool = False) -> Response:
    """One credential; after a refused edit its form as it was `typed`, but for the values, and after another refusal what
    was chosen in Sharing or ticked in Delete."""
    credential = service.get_visible(db, user, credential_id)
    shown = service.view(db, request.app.state.secret_box, user, credential)
    project = db.get(Project, credential.project_id)
    members, people, teams = [], [], []
    if shown["may_manage"]:
        taken = set()
        for row in sharing.members(db, user, credential.id):
            kind, who = ("user", db.get(User, row.user_id)) if row.user_id else ("group", db.get(Group, row.group_id))
            taken.add((kind, row.user_id or row.group_id))
            members.append({"id": row.id, "name": who.name if who is not None else "",
                            "role": ROLE_NAMES.get(row.role, row.role)})
        people, teams = _choices(db, user, taken)
    return render(request, "credential.html", {
        "section": "credentials", "credential": credential, "shown": shown,
        "project": service.project_label(db, user, project.id),
        "type_name": TYPE_NAMES.get(credential.type, credential.type),
        "fields": [(name, i18n.translate(FIELD_NAMES[name])) for name in kinds.FIELDS.get(credential.type, ())],
        "hints": {name: hint_of(credential.type, name) for name in kinds.FIELDS.get(credential.type, ())},
        "choices": {name: [("", i18n.translate(AS_IT_IS)), *choice_list(kind, name)] for kind, name in kinds.CHOICES
                    if kind == credential.type},
        "clearable": {environment: [name for name in (shown["set"] or {}).get(environment, ())
                                    if name in kinds.OPTIONAL.get(credential.type, ())]
                      for environment in CREDENTIAL_ENVIRONMENTS},
        "sent_to_hosts": credential.type in HOSTS_OF,
        "workflows": _workflow_choices(db, user, credential) if shown["may_manage"] else [],
        "used_in": _used_in(db, user, credential),
        "stores": _stores(db), "referable": kinds.SECRET_FIELDS, "sources": _sources(credential, shown),
        **store_place(db, user), "typed": typed or _as_it_is(credential),
        "store_name": service.store_name(db, credential) or "Flowyard",
        "current_refs": {environment: placing.foreign(credential.refs, environment)
                         for environment in CREDENTIAL_ENVIRONMENTS},
        "named_by": service.named_by(db, credential) if shown["may_manage"] else None,
        "members": members, "people": people, "teams": teams,
        "roles": [(role, i18n.translate(label)) for role, label in ROLE_NAMES.items()],
        "oauth": _oauth(db, credential, shown),
        "typed_member": typed_member or {}, "left_in_vault": left_in_vault,
        "problems": problems or [], "open_form": open_form}, status_code=status_code)


def _as_it_is(credential: Any) -> dict[str, Any]:
    """The form Edit of a credential nobody typed anything into yet."""
    return {"name": credential.name, "production_hosts": credential.production_hosts, "uat_hosts": credential.uat_hosts,
            "workflow": str(credential.workflow_id or ""), "whole_project": credential.workflow_id is None,
            "store": str(credential.store_id or ""), "uat_uses_production": credential.uat_uses_production,
            "clear_uat": False}


def _workflow_choices(db: Session, user: User, credential: Any) -> list[tuple[str, str]]:
    """The workflows a credential may be of: those of its project the person may edit, and the one it is of, also when
    they do not see it (an owner by sharing)."""
    found = [(one[0], one[1]) for one in _editable_workflows(db, user, [credential.project_id])]
    if credential.workflow_id is not None and str(credential.workflow_id) not in {one[0] for one in found}:
        found.insert(0, (str(credential.workflow_id), _used_in(db, user, credential)))
    return found


def _oauth(db: Session, credential: Any, shown: dict[str, Any]) -> dict[str, Any] | None:
    """An OAuth2 credential's connection per environment (plan 45): who connected it, until when; never a token. UAT
    without values of its own that uses production's has no connection of its own either."""
    if credential.type != "oauth2":
        return None
    zone = instance_settings.time_zone(db)
    found = oauth2.status(db, credential)
    own = {"production": True, "uat": bool((shown["set"] or {}).get("uat")) or not credential.uat_uses_production}
    return {"may_connect": shown["may_manage"],
            "environments": [{"name": name, "connected": name in found, "own": own[name],
                              "lasts": found.get(name, {}).get("lasts"),
                              "at": exact_time(found.get(name, {}).get("connected_at"), zone),
                              "by": found.get(name, {}).get("by", ""),
                              "until": exact_time(found.get(name, {}).get("expires_at"), zone)}
                             for name in CREDENTIAL_ENVIRONMENTS]}


@router.get("/credentials")
def credentials(request: Request, workflow: str = "", user: User = Depends(require_user),
                db: Session = DB) -> Response:
    """?workflow=<id> (the step window's New credential, plan 24): that workflow chosen, with its project."""
    typed: dict[str, Any] = {}
    chosen = projects.by_id(db, Workflow, number(workflow))
    if _may_edit(db, user, chosen):
        typed = {"workflow": str(chosen.id), "project": str(chosen.project_id)}
    return list_page(request, db, user, typed=typed)


@router.get("/credentials/secrets")
def vault_secrets(request: Request, store: int, project: int, workflow: str = "", user: User = Depends(require_user),
                  _asks: None = ASKS, db: Session = DB) -> Response:
    """The secrets a credential of this project (or of its one workflow) may take from a connection: their
    names, never a value; for an editor of the project (plan 24). None Flowyard made for a credential (placing)."""
    found = projects.get_visible(db, user, project)
    if not access.may_take_secrets(db, user, found):  # an admin's override takes no secret
        raise projects.NotFound()
    allowed = {keys.existing(db, found)}  # a GET makes no key: none yet, no secret carries it
    chosen = projects.by_id(db, Workflow, number(workflow))
    if chosen is not None and chosen.project_id == found.id and _may_edit(db, user, chosen):
        allowed.add(keys.existing(db, chosen))
    allowed.discard(None)
    if not allowed:
        return JSONResponse({"production": [], "uat": []})
    client = connections.client(request.app.state.secret_box, connections.get(db, store))
    db.commit()  # nothing of the database is held while the vault answers
    try:  # only the secrets of these keys are read (Vault: their data's names)
        listed: dict[str, Any] = {environment: [secret.ref for secret in client.list(environment, wanted=allowed)
                                                if secret.own is None] for environment in CREDENTIAL_ENVIRONMENTS}
    except StoreFailed as failed:
        return JSONResponse({"error": words(failed)})
    if client.cut:
        listed["note"] = i18n.translate(CUT)
    return JSONResponse(listed)


@router.get("/credentials/{credential_id}")
def credential(request: Request, credential_id: int, user: User = Depends(require_user),
               db: Session = DB) -> Response:
    return one_page(request, db, user, credential_id)


@router.post("/credentials")
def create(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_user),
           _asks: None = ASKS, db: Session = DB, form: FormData = Depends(posted)) -> Response:
    typed = _typed(form)
    kind = typed["type"]
    try:
        made = service.create(db, user, request.app.state.secret_box,
                              project_id=number(typed["project"]) or 0, name=typed["name"],
                              type=kind, production=_values(form, "production", kind), uat=_values(form, "uat", kind),
                              production_hosts=typed["production_hosts"], uat_hosts=typed["uat_hosts"],
                              uat_uses_production=typed["uat_uses_production"], **_scope(form),
                              store_id=_store_of(form), references=_references(form), ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        return list_page(request, db, user, problems=problems_of(refused, FIELDS), typed=typed, status_code=422)
    db.commit()
    return RedirectResponse(f"/credentials/{made.id}?saved=credential_created", status_code=303)


@router.post("/credentials/{credential_id}")
def update(request: Request, credential_id: int, _csrf: None = Depends(require_csrf),
           user: User = Depends(require_user), _asks: None = ASKS, db: Session = DB,
           form: FormData = Depends(posted)) -> Response:
    kind, typed = service.get_visible(db, user, credential_id).type, _typed(form)
    try:
        changed = service.update(
            db, user, request.app.state.secret_box, credential_id, name=typed["name"],
            production=_values(form, "production", kind), uat=_values(form, "uat", kind), clear_uat=typed["clear_uat"],
            # only a kind sent to hosts has their fields
            production_hosts=typed["production_hosts"] if "production_hosts" in form else None,
            uat_hosts=typed["uat_hosts"] if "uat_hosts" in form else None,
            uat_uses_production=typed["uat_uses_production"], **_scope(form),
            store_id=_store_of(form) if "store" in form else service.KEEP, references=_references(form),
            ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        return one_page(request, db, user, credential_id, problems=problems_of(refused, FIELDS), open_form="edit",
                        typed=typed, status_code=422)
    db.commit()
    code = "credential_saved_left_in_vault" if getattr(changed, "left_in_vault", None) else "credential_saved"
    return RedirectResponse(f"/credentials/{credential_id}?saved={code}", status_code=303)


@router.post("/credentials/{credential_id}/move")
def move(request: Request, credential_id: int, _csrf: None = Depends(require_csrf),
         user: User = Depends(require_user), _asks: None = ASKS, db: Session = DB,
         form: FormData = Depends(posted)) -> Response:
    """An admin of the instance moves a credential's values to another place, from the list (the owner, 7. 12.)."""
    try:
        moved = places.move(db, user, request.app.state.secret_box, credential_id, _store_of(form),
                             ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        problems = problems_of(refused, {**FIELDS, "store": "move-store"})  # in the Move dialog it came from, open again
        return list_page(request, db, user, problems=problems, status_code=422,
                         open_form=opened_dialog(f"move-{credential_id}", problems))
    db.commit()
    code = "credential_moved_left_in_vault" if getattr(moved, "left_in_vault", None) else "credential_moved"
    return RedirectResponse(f"/credentials?saved={code}", status_code=303)


@router.post("/credentials/{credential_id}/delete")
def delete(request: Request, credential_id: int, _csrf: None = Depends(require_csrf),
           user: User = Depends(require_user), _asks: None = ASKS, db: Session = DB,
           form: FormData = Depends(posted)) -> Response:
    anyway = form.get("even_if_vault_fails") == "on"
    try:
        left = service.delete(db, user, credential_id, box=request.app.state.secret_box, even_if_vault_fails=anyway,
                              ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        return one_page(request, db, user, credential_id, problems=problems_of(refused, FIELDS), open_form="delete",
                        left_in_vault=anyway, status_code=422)
    db.commit()
    code = "credential_deleted_left_in_vault" if left else "credential_deleted"
    return RedirectResponse(f"/credentials?saved={code}", status_code=303)


@router.post("/credentials/{credential_id}/members")
def share(request: Request, credential_id: int, _csrf: None = Depends(require_csrf),
          user: User = Depends(require_user), db: Session = DB,
          form: FormData = Depends(posted)) -> Response:
    try:
        sharing.share(db, user, credential_id, **chosen_member(str(form.get("member") or "")),
                      role=str(form.get("role") or ""), ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        return one_page(request, db, user, credential_id, problems=problems_of(refused, FIELDS), open_form="sharing",
                        typed_member={"member": str(form.get("member") or ""), "role": str(form.get("role") or "")},
                        status_code=422)
    db.commit()
    return RedirectResponse(f"/credentials/{credential_id}?saved=credential_shared#sharing", status_code=303)


@router.post("/credentials/{credential_id}/members/{member_id}/remove")
def unshare(request: Request, credential_id: int, member_id: int, _csrf: None = Depends(require_csrf),
            user: User = Depends(require_user), db: Session = DB) -> Response:
    sharing.unshare(db, user, credential_id, member_id, ip=client_ip(request))
    db.commit()
    return RedirectResponse(f"/credentials/{credential_id}?saved=credential_unshared#sharing", status_code=303)
