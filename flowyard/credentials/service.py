# SPDX-License-Identifier: AGPL-3.0-or-later
"""Credentials: list, read without values, create, change and delete (spec
2026-11-29-flowyard-credentials-design.md; plan 21, Task 2). Rights in access.py; what a kind holds in kinds.py; values
only through store.py, or in a vault through keeping.py; sharing in sharing.py. Nothing here returns a value: view() says
which values are set, by name.

A credential whose values are in a vault, before or after a change, is changed in three steps: what the database knows
is read and checked, the vault is asked and written with nothing of the database held, and then the database takes the
change - these commit by themselves. One kept in Flowyard is changed in the caller's transaction."""
from __future__ import annotations

import contextlib
import copy
import dataclasses
from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import Text, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit, projects, roles, workflows
from ..definitions import Problem
from ..i18n_keys import N_
from ..models import (CREDENTIAL_ENVIRONMENTS, CREDENTIAL_TYPES, Credential, CredentialMember, Project, SecretStore, User,
                      Workflow, WorkflowVersion, utcnow)
from ..models.credentials import MAX_CREDENTIAL_NAME, MAX_CREDENTIAL_NAME_KEY
from ..projects import FieldProblem, Invalid, NotFound
from ..secret_box import SecretBox
from ..secrets import connections, placing
from ..secrets import values as kept_values
from ..secrets.base import StoreFailed
from ..text_keys import fold
from . import access, cleanup, keeping, kinds, oauth2, places, store

NAME_MISSING = N_("A name has 1 to 100 characters.")
NAME_TAKEN = N_("Another credential of the project has this name.")
UNKNOWN_TYPE = N_("This kind of credential is unknown.")
CHOOSE_WORKFLOW = N_("Choose its workflow, or tick For the whole project.")
NO_SUCH_STORE = N_("Choose Flowyard or a connection.")
NO_STORE = N_("A secret comes from a vault: choose where the values are kept.")
OTHER_WORKFLOW = N_("This credential belongs to another workflow.")
KEEP = object()  # update(store_id=KEEP): where its values are kept stays
NOT_ITS_WORKFLOW = N_("Choose a workflow of its project that you may edit.")
BAD_HOSTS = N_("One host a line: a name such as api.example.com or *.example.com.")
HOSTS_REQUIRED = N_("Fill in the hosts it may go to: without them its values go nowhere.")
MAY_NOT_MANAGE = N_("You may not change this credential. Ask its project's owner.")
MAY_NOT_CREATE = N_("An editor of the project makes its credentials.")
NAME_TEXTS = (NAME_MISSING, NAME_MISSING, NAME_MISSING)

References = dict[str, dict[str, str]]  # environment -> field -> a secret of the vault


def list_visible(db: Session, viewer: Any) -> list[Credential]:
    return list(db.scalars(select(Credential).where(access.visible_condition(viewer))
                           .order_by(Credential.name_key, Credential.id)))


def get_visible(db: Session, viewer: Any, credential_id: Any) -> Credential:
    found = projects.by_id(db, Credential, credential_id)
    if found is None or not access.may_read(db, viewer, found) \
            or db.scalar(select(Project.deleted_at).where(Project.id == found.project_id)) is not None:
        raise NotFound()
    return found


def managed(db: Session, actor: User, credential_id: Any) -> Credential:
    credential = get_visible(db, actor, credential_id)
    if not access.may_manage(db, actor, credential):
        raise roles.Forbidden(MAY_NOT_MANAGE)
    return credential


def project_label(db: Session, viewer: Any, project_id: int) -> str:
    """The name of a credential's project for one who sees it; "" for one it is only shared with (the name
    of a team project is its members'; review of plan 21)."""
    try:
        return projects.label(projects.get_visible(db, viewer, project_id), viewer)
    except NotFound:
        return ""


def views(db: Session, box: SecretBox, viewer: Any, found: list[Credential]) -> list[dict[str, Any]]:
    """What a reader sees of each: never a value. Which values are set, by name, for one who may use or manage it; who
    made it, for a person."""
    rights, stores = access.rights(db, viewer, found), dict(db.execute(select(SecretStore.id, SecretStore.name)).all())
    makers = dict(db.execute(select(User.id, User.name).where(User.id.in_({one.created_by for one in found}))).all())
    return [{"id": one.id, "name": one.name, "type": one.type, "project": one.project_id,
             "production_hosts": access.parse_hosts(one.production_hosts), "uat_hosts": access.parse_hosts(one.uat_hosts),
             "uat_uses_production": one.uat_uses_production,
             "set": {environment: kept_values.names(box, one, environment) for environment in CREDENTIAL_ENVIRONMENTS}
             if any(rights[one.id]) else None,
             "store": stores.get(one.store_id), "workflow": one.workflow_id, "may_use": rights[one.id][0],
             "may_manage": rights[one.id][1], **({"created_by": makers.get(one.created_by)} if isinstance(viewer, User) else {})}
            for one in found]


def view(db: Session, box: SecretBox, viewer: Any, credential: Credential) -> dict[str, Any]:
    return views(db, box, viewer, [credential])[0]


def store_name(db: Session, credential: Credential) -> str | None:
    """Where its values are kept: a connection's name, None for Flowyard."""
    found = db.get(SecretStore, credential.store_id) if credential.store_id is not None else None
    return found.name if found is not None else None


# --- what a form gives, checked ---------------------------------------------------------------------------------------

def _hosts(field: str, text: str, problems: list[FieldProblem]) -> str:
    try:
        return "\n".join(access.parse_hosts(text))
    except ValueError:
        problems.append(FieldProblem(field, BAD_HOSTS))
        return ""


def _hosts_needed(kind: str, hosts: str, uat_hosts: str, uat_has_values: bool, problems: list[FieldProblem]) -> None:
    """A kind sent to hosts needs them for production, and for UAT when it has values of its own."""
    if kind not in kinds.HOST_KINDS or any(one.field in ("production_hosts", "uat_hosts") for one in problems):
        return
    if not hosts:
        problems.append(FieldProblem("production_hosts", HOSTS_REQUIRED))
    if uat_has_values and not uat_hosts:
        problems.append(FieldProblem("uat_hosts", HOSTS_REQUIRED))


def _name_taken(db: Session, project_id: int, name: str, except_id: int | None) -> bool:
    return db.scalar(select(Credential.id).where(Credential.project_id == project_id, Credential.name_key == fold(name),
                                                 Credential.id != (except_id or 0))) is not None


def _name(db: Session, project_id: int, name: str, except_id: int | None, problems: list[FieldProblem]) -> str:
    name = (name or "").strip()
    found = projects.name_problems(name, max_length=MAX_CREDENTIAL_NAME, max_key_length=MAX_CREDENTIAL_NAME_KEY,
                                   texts=NAME_TEXTS)
    if not found and _name_taken(db, project_id, name, except_id):
        found = [FieldProblem("name", NAME_TAKEN)]
    problems += found
    return name


def _workflow(db: Session, actor: User, project_id: int, for_whole_project: bool, workflow_id: Any,
              problems: list[FieldProblem]) -> int | None:
    """The one workflow of a credential (plan 24, the checkbox For the whole project not ticked): of its
    project, one the person may edit; None for the whole project."""
    if for_whole_project:
        return None
    if workflow_id in (None, ""):
        problems.append(FieldProblem("workflow", CHOOSE_WORKFLOW))
        return None
    with contextlib.suppress(NotFound, roles.Forbidden):
        workflow = workflows.get_as(db, actor, workflow_id, "editor")
        if workflow.project_id == project_id:
            return workflow.id
    problems.append(FieldProblem("workflow", NOT_ITS_WORKFLOW))
    return None


def _store(db: Session, store_id: Any, problems: list[FieldProblem]) -> SecretStore | None:
    if store_id is None:
        return None
    found = projects.by_id(db, SecretStore, store_id)
    if found is None:
        problems.append(FieldProblem("store", NO_SUCH_STORE))
    return found


def _with(given: dict[str, Any] | None, chosen: dict[str, str]) -> dict[str, Any]:
    """The typed values with a sign for each field a secret of the vault was chosen for: it counts as set."""
    return {**(given or {}), **dict.fromkeys(chosen, kinds.REFERENCED)}


def _written(db: Session, credential: Credential, write: Callable[[], None]) -> None:
    """The credential written; Invalid when its name was taken at the same moment, NotFound when what it belongs to is
    gone."""
    rows = [(Project, credential.project_id), *([(Credential, credential.id)] if credential.id else []),
            *([(Workflow, credential.workflow_id)] if credential.workflow_id else []),
            *([(SecretStore, credential.store_id)] if credential.store_id else [])]
    try:
        with projects.not_found_if_gone(db, *rows):
            write()
            db.flush()
    except IntegrityError:
        raise Invalid([FieldProblem("name", NAME_TAKEN)]) from None


# --- create -----------------------------------------------------------------------------------------------------------

def _editable(db: Session, actor: User, project_id: Any) -> Project:
    project = projects.get_visible(db, actor, project_id)
    if not roles.at_least(roles.effective_role(db, actor, project), "editor"):
        raise roles.Forbidden(MAY_NOT_CREATE)
    return project


def create(db: Session, actor: User, box: SecretBox, *, project_id: int, name: str, type: str,
           production: dict[str, Any], uat: dict[str, Any] | None = None, production_hosts: str = "",
           uat_hosts: str = "", uat_uses_production: bool = False, for_whole_project: bool = True,
           workflow_id: Any = None, store_id: int | None = None, references: References | None = None,
           ip: str | None = None) -> Credential:
    """A credential; its values kept in Flowyard (`store_id` None) or in a connection to a vault, where a secret
    field may instead reference an existing secret (`references`; plan 24)."""
    project = _editable(db, actor, project_id)
    problems: list[FieldProblem] = []
    name = _name(db, project.id, name, None, problems)
    workflow = _workflow(db, actor, project.id, for_whole_project, workflow_id, problems)
    if type not in CREDENTIAL_TYPES:
        problems.append(FieldProblem("type", UNKNOWN_TYPE))
    connection = _store(db, places.placed(db, actor, store_id), problems)
    chosen = {environment: dict((references or {}).get(environment) or {}) for environment in CREDENTIAL_ENVIRONMENTS}
    values = {environment: kinds.checked(environment, type, _with(given, chosen[environment]), None, problems,
                                         required=environment == "production")
              for environment, given in (("production", production), ("uat", uat))}
    hosts, uat_list = _hosts("production_hosts", production_hosts, problems), _hosts("uat_hosts", uat_hosts, problems)
    _hosts_needed(type, hosts, uat_list, bool(values["uat"]), problems)
    if any(chosen.values()) and connection is None:
        problems.append(FieldProblem("store", NO_STORE))
    if problems:
        raise Invalid(problems)

    def made(refs: placing.Refs | None) -> Credential:
        now = utcnow()
        credential = Credential(project_id=project_id, name=name, name_key=fold(name), type=type, production_hosts=hosts,
                                uat_hosts=uat_list, uat_uses_production=bool(uat_uses_production), created_by=actor.id,
                                created_at=now, updated_at=now, workflow_id=workflow, refs=refs,
                                store_id=connection.id if connection else None)
        if connection is None:
            _keep_here(box, credential, values)
        _written(db, credential, lambda: db.add(credential))
        # its maker manages it (review of plan 21, I3: an editor could not rotate the token they made)
        db.add(CredentialMember(credential_id=credential.id, user_id=actor.id, role="owner", added_by=actor.id,
                                added_at=now))
        _said(db, actor, credential, "created", ip, name=name, type=type, project=project_id, maker_owns_it=True,
              workflow=workflow)
        if placing.names(refs):
            _said(db, actor, credential, "values_in_vault", ip, store=connection.name, names=placing.names(refs))
        if credential.uat_uses_production:  # the explicit exception of M22, audited as when it is ticked later
            _said(db, actor, credential, "uat_uses_production", ip, on=True)
        db.flush()
        return credential

    if connection is None:
        return made(None)
    asked = _Asked(db, box, actor, connection, project_id, workflow, chosen)
    db.commit()
    with keeping.undoing(db) as back:
        refs = asked.fill(name, values, None, CREDENTIAL_ENVIRONMENTS, back)
        db.expire_all()  # the vault took its time: what was read before is read again
        _editable(db, actor, project_id)
        asked.still_there(db)
        credential = made(refs)
        db.commit()
    return credential


def _keep_here(box: SecretBox, credential: Credential, values: dict[str, dict[str, str]]) -> None:
    """The values kept in Flowyard, encrypted; of an environment without any, nothing."""
    for environment, found in values.items():
        if found:
            store.put(box, credential, environment, found)
        else:
            store.delete(credential, environment)


def _said(db: Session, actor: User, credential: Credential, action: str, ip: str | None, **details: Any) -> None:
    audit.record(db, f"credential.{action}", actor=actor, target_type="credential", target_id=credential.id,
                 details=details, ip=ip)


class _Asked:
    """What a vault is asked for a credential of a project, or of its one workflow: everything of the database it takes is
    read here, and the keys made when missing, so that the caller commits before the vault is asked."""

    def __init__(self, db: Session, box: SecretBox, actor: User, connection: SecretStore, project_id: int,
                 workflow_id: int | None, chosen: References, before: Credential | None = None) -> None:
        self.client, self.name, self.references = connections.client(box, connection), connection.name, chosen
        self.store_id = connection.id
        self.keys = placing.keys_for(db, project_id, workflow_id)
        self.allowed = self.keys | placing.keys_for(db, project_id, None)  # what a referenced secret may carry
        # until the database has another workflow of it, its secrets carry the keys of both
        self.rekeyed = before is not None and before.workflow_id != workflow_id
        self.carried = self.keys | (placing.keys_for(db, project_id, before.workflow_id) if self.rekeyed else set())
        # a secret chosen anew, by an editor of the project by membership: an admin's override takes no secret
        self.may_choose = access.may_take_secrets(db, actor, db.get(Project, project_id))

    def _check(self, refs: placing.Refs | None) -> None:
        problems: list[FieldProblem] = []
        if self.may_choose:
            placing.check(self.client, self.references, self.allowed, problems)
        else:
            problems = [FieldProblem(f"{environment}.{field}", placing.NOT_ITS_SECRET)
                        for environment, chosen in self.references.items() for field in chosen]
        if self.rekeyed:  # what it takes already must carry a key it may use now (review of plan 24, I7)
            placing.check(self.client, {one: placing.foreign(refs, one) for one in CREDENTIAL_ENVIRONMENTS}, self.allowed,
                          problems)
        if problems:
            raise Invalid(problems)

    def fill(self, name: str, values: dict[str, dict[str, str]], refs: placing.Refs | None, environments: Iterable[str],
             back: keeping.Back) -> placing.Refs:
        """The refs once the values of `environments` are in the vault; the others stay as they were in `refs`."""
        self._check(refs)
        marks, found = {}, {}
        for environment in CREDENTIAL_ENVIRONMENTS:
            if environment in environments:
                mark, named = keeping.write(self.client, name, self.carried, environment, values[environment],
                                            self.references[environment], refs, back)
            else:
                mark, named = placing.mark_of(refs, environment), (refs or {}).get(environment) or {}
                if mark and self.rekeyed:
                    self.client.rekey_own(environment, mark, self.carried)
            marks.update({environment: mark} if mark else {})
            found.update({environment: named} if named else {})
        return {"_mark": marks, **found}

    def still_there(self, db: Session) -> None:
        """Invalid when the connection was deleted meanwhile: nobody used it."""
        if db.get(SecretStore, self.store_id) is None:
            raise Invalid([FieldProblem("store", NO_SUCH_STORE)])

    def settle(self, refs: placing.Refs) -> None:
        """Another workflow's key once the database has it: the former one goes. One left there does no harm."""
        if self.rekeyed:
            with contextlib.suppress(StoreFailed):
                for environment, mark in refs["_mark"].items():
                    self.client.anew().rekey_own(environment, mark, self.keys)


# --- change -----------------------------------------------------------------------------------------------------------

@dataclasses.dataclass
class _Change:
    """A change of a credential as its form asks for it, checked against what the database knows."""

    name: str
    production_hosts: str
    uat_hosts: str
    workflow_id: int | None
    old: SecretStore | None  # where the values are kept, and where after it (None: in Flowyard)
    connection: SecretStore | None
    values: dict[str, dict[str, str]]  # of each environment after it: typed, or a sign of kinds (KEPT, REFERENCED)
    references: References  # chosen anew
    environments: list[str]  # whose values change; all that have any when they move
    disconnected: list[str]  # an OAuth2 credential's, whose tokens were got with other settings
    said: list[str]  # what the audit names as changed

    @property
    def moving(self) -> bool:
        return self.old is not self.connection


def _change(db: Session, actor: User, box: SecretBox, credential: Credential, store_id: Any, *, name: str | None,
            typed: dict[str, dict[str, Any] | None], clear_uat: bool, production_hosts: str | None,
            uat_hosts: str | None, for_whole_project: bool | None, workflow_id: Any,
            references: References | None) -> _Change:
    problems: list[FieldProblem] = []
    workflow = credential.workflow_id
    if for_whole_project or for_whole_project is False and (workflow_id is None or workflow_id != credential.workflow_id):
        # else as it is, also for one who does not see its workflow (an owner by sharing had to open it to the project to
        # change its token)
        workflow = _workflow(db, actor, credential.project_id, for_whole_project, workflow_id, problems)
    new_name = _name(db, credential.project_id, name, credential.id, problems) if name is not None else credential.name
    old = db.get(SecretStore, credential.store_id) if credential.store_id is not None else None
    connection = old if store_id is KEEP else _store(db, store_id, problems)
    moving = old is not connection
    chosen, values, before = {}, {}, {}
    for environment in CREDENTIAL_ENVIRONMENTS:
        # where a secret of the vault itself was taken, one is chosen again in another place
        there = {} if moving else placing.foreign(credential.refs, environment)
        if old is None:
            kept = store.get(box, credential, environment) or {}
            before[environment] = {field: value for field, value in kept.items() if value}
        else:
            before[environment] = {**dict.fromkeys(placing.own(credential.refs, environment), kinds.KEPT),
                                   **dict.fromkeys(there, kinds.REFERENCED)}
        chosen[environment] = {field: ref for field, ref in ((references or {}).get(environment) or {}).items()
                               if there.get(field) != ref}  # the form sends again what is chosen already
        if clear_uat and environment == "uat":
            values[environment], chosen[environment] = {}, {}
            continue
        values[environment] = kinds.checked(environment, credential.type, _with(typed[environment], chosen[environment]),
                                            before[environment], problems,
                                            required=environment == "production" and not before[environment])
    hosts = credential.production_hosts if production_hosts is None \
        else _hosts("production_hosts", production_hosts, problems)
    uat_list = credential.uat_hosts if uat_hosts is None else _hosts("uat_hosts", uat_hosts, problems)
    _hosts_needed(credential.type, hosts, uat_list, bool(values["uat"]), problems)
    if any(chosen.values()) and connection is None:
        problems.append(FieldProblem("store", NO_STORE))
    if problems:
        raise Invalid(problems)
    changed = [one for one in CREDENTIAL_ENVIRONMENTS if values[one] != before[one] or chosen[one]]
    said = [key for key, was, now in (
        ("name", credential.name, new_name), ("production_hosts", credential.production_hosts, hosts),
        ("uat_hosts", credential.uat_hosts, uat_list), ("workflow", credential.workflow_id, workflow),
        ("store", credential.store_id, connection.id if connection else None)) if was != now] + changed
    return _Change(new_name, hosts, uat_list, workflow, old, connection, values, chosen,
                   [one for one in CREDENTIAL_ENVIRONMENTS if one in changed or moving and values[one]],
                   [one for one in changed if credential.type == "oauth2" and any(
                       values[one].get(field) != before[one].get(field) for field in oauth2.SETTINGS)], sorted(said))


def _save(db: Session, actor: User, credential: Credential, change: _Change, uat_uses_production: bool | None,
          ip: str | None) -> None:
    """The change taken by the database, but for the values, with its audit."""
    turned = uat_uses_production is not None and bool(uat_uses_production) != credential.uat_uses_production

    def write() -> None:
        credential.name, credential.name_key = change.name, fold(change.name)
        credential.production_hosts, credential.uat_hosts = change.production_hosts, change.uat_hosts
        credential.workflow_id, credential.updated_at = change.workflow_id, utcnow()
        if turned:
            credential.uat_uses_production = bool(uat_uses_production)

    _written(db, credential, write)
    if change.disconnected:
        oauth2.disconnect(db, credential.id, change.disconnected)
    if turned:  # the explicit exception of M22: a UAT run then takes the production values
        _said(db, actor, credential, "uat_uses_production", ip, on=credential.uat_uses_production)
    _said(db, actor, credential, "updated", ip, changed=change.said)


def update(db: Session, actor: User, box: SecretBox, credential_id: Any, *, name: str | None = None,
           production: dict[str, Any] | None = None, uat: dict[str, Any] | None = None, clear_uat: bool = False,
           production_hosts: str | None = None, uat_hosts: str | None = None, uat_uses_production: bool | None = None,
           for_whole_project: bool | None = None, workflow_id: Any = None, store_id: Any = KEEP,
           references: References | None = None, ip: str | None = None, by_admin: bool = False) -> Credential:
    """Change a credential; a value left empty stays as it was (nobody reads it back to send it again);
    `for_whole_project` None: its project or workflow as it was; `store_id` another place: its values move
    there (Flowyard's own; a referenced secret is chosen again), and what Flowyard made in the old place goes.
    A vault that does not answer stops only a change of values, or of the scope: a name or hosts change go on. When
    the old place cannot be cleaned, `credential.left_in_vault` names it (the page says so)."""
    def found() -> tuple[Credential, _Change]:
        credential, place = places.target(db, actor, credential_id, store_id, by_admin)
        return credential, _change(
            db, actor, box, credential, place, name=name, typed={"production": production, "uat": uat},
            clear_uat=clear_uat, production_hosts=production_hosts, uat_hosts=uat_hosts,
            for_whole_project=for_whole_project, workflow_id=workflow_id, references=references)

    credential, _ = found()
    with keeping.alone(db, credential.id):  # one kept here too: another may be moving it into a vault
        credential, change = found()  # as it is now that nobody else changes it
        in_vault = change.old is not None or change.connection is not None
        if in_vault and (change.environments or change.moving or change.workflow_id != credential.workflow_id):
            _update_in_vault(db, actor, box, credential, change, uat_uses_production, ip, by_admin)
        else:
            if change.environments:
                _keep_here(box, credential, change.values)
            _save(db, actor, credential, change, uat_uses_production, ip)
        db.commit()
    return credential


def _update_in_vault(db: Session, actor: User, box: SecretBox, credential: Credential, change: _Change,
                     uat_uses_production: bool | None, ip: str | None, by_admin: bool) -> None:
    """A change of what a vault keeps, or is to keep, or kept."""
    credential_id, refs, before = credential.id, credential.refs, keeping.left(db, box, credential)
    read_at = credential.updated_at
    asked = _Asked(db, box, actor, change.connection, credential.project_id, change.workflow_id, change.references,
                   credential) if change.connection is not None else None
    db.commit()
    with keeping.undoing(db) as back:
        values = keeping.read_kept(before.client if before else None, refs, {
            one: change.values[one] if one in change.environments else {} for one in CREDENTIAL_ENVIRONMENTS},
            change.moving)
        new = asked.fill(change.name, values, None if change.moving else refs, change.environments, back) if asked else None
        db.expire_all()  # the vault took its time: what was read before is read again
        places.target(db, actor, credential_id, KEEP, by_admin)
        if credential.updated_at != read_at:  # another server on the same database changed it meanwhile
            raise Invalid([FieldProblem("store", keeping.BUSY)])
        if asked:
            asked.still_there(db)
        _keep_here(box, credential, values if new is None else dict.fromkeys(CREDENTIAL_ENVIRONMENTS, {}))
        credential.store_id, credential.refs = change.connection.id if change.connection else None, new
        _save(db, actor, credential, change, uat_uses_production, ip)
        if placing.names(new, change.environments):
            _said(db, actor, credential, "values_in_vault", ip, store=asked.name,
                  names=placing.names(new, change.environments))
        db.commit()
    if asked:
        asked.settle(new)
    if before:  # all it had there, or what the environments no longer keep
        gone = tuple(one for one in CREDENTIAL_ENVIRONMENTS
                     if change.moving or placing.mark_of(refs, one) != placing.mark_of(new, one))
        credential.left_in_vault = ", ".join(keeping.clean(db, actor, [dataclasses.replace(before, environments=gone)], ip))


def delete(db: Session, actor: User, credential_id: Any, *, box: SecretBox | None = None,
           even_if_vault_fails: bool = False, ip: str | None = None) -> str:
    """Delete it, and the secrets Flowyard made for it in a vault (one it only references stays); the versions
    that name it keep the id (never given again), and their steps fail at run. A vault that fails: it stays,
    unless `even_if_vault_fails`. The name of the vault that keeps its secrets there, having failed; "" for none."""
    credential = managed(db, actor, credential_id)
    if credential.store_id is None:
        if not cleanup.forget(db, actor, credential, ip):
            raise NotFound()
        return ""
    with keeping.alone(db, credential.id):
        gone = keeping.left(db, box, managed(db, actor, credential_id))
        db.commit()
        if gone is not None and not even_if_vault_fails:
            keeping.reachable(gone)
        db.expire_all()
        cleanup.forget(db, actor, managed(db, actor, credential_id), ip)
        db.commit()
        kept = keeping.clean(db, actor, [gone], ip)
        db.commit()
    return ", ".join(kept)


def named_by(db: Session, credential: Credential) -> int:
    """How many workflows name the credential in a version that runs or is edited: the newest, the UAT and
    the production one (what the page says before Delete; review of plan 21, I2); none in the trash."""
    newest = select(func.max(WorkflowVersion.number)).where(WorkflowVersion.workflow_id == Workflow.id) \
        .correlate(Workflow).scalar_subquery()
    # a definition names it as {"slot": id}: only one that may is read
    text = cast(WorkflowVersion.definition, Text)
    query = select(Workflow.id, WorkflowVersion.definition).join(WorkflowVersion, WorkflowVersion.workflow_id == Workflow.id) \
        .where(Workflow.deleted_at.is_(None), or_(text.contains(f"{credential.id}}}"), text.contains(f"{credential.id},")),
               or_(WorkflowVersion.number == newest, WorkflowVersion.id == Workflow.uat_version_id,
                   WorkflowVersion.id == Workflow.production_version_id))
    if credential.workflow_id is not None:
        query = query.where(Workflow.id == credential.workflow_id)
    return len({workflow_id for workflow_id, definition in db.execute(query)
                if credential.id in _named(definition).values()})


# --- the credentials a workflow names ---------------------------------------------------------------------------------

MAY_NOT_USE = N_("You may not use this credential.")


def _named(definition: Any) -> dict[tuple[str, str], Any]:
    return {(node.get("id"), slot): chosen for node in (definition or {}).get("nodes", [])
            for slot, chosen in (node.get("credentials") or {}).items() if chosen is not None}


def unusable(db: Session, actor: User, definition: Any, workflow_id: int | None) -> list[Problem]:
    """The credentials its steps name that the actor may not use in the workflow (None: in a new one), each at its step
    and slot, with its name for who may see it. A version they save has none of them: its runs act for them (the owner, 26.
    12. 2026; until then one that was there before was a warning, and its step failed at the run)."""
    found = []
    for (node_id, slot), chosen in _named(definition).items():
        credential = projects.by_id(db, Credential, chosen)
        if credential is not None and credential.workflow_id not in (None, workflow_id):
            said = OTHER_WORKFLOW
        elif credential is None or not access.may_use(db, actor, credential):
            said = MAY_NOT_USE
        else:
            continue
        name = credential.name if credential is not None and access.may_read(db, actor, credential) else None
        found.append(Problem(node_id, slot, said, {"credential": name}))
    return found


def for_copy(db: Session, actor: User, definition: dict[str, Any]) -> dict[str, Any]:
    """The definition of a copy the actor makes: without what they may not use there."""
    copied = copy.deepcopy(definition)
    steps = {node["id"]: node for node in copied.get("nodes", [])}
    for one in unusable(db, actor, definition, None):
        del steps[one.node_id]["credentials"][one.field]
    return copied
