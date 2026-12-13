# SPDX-License-Identifier: AGPL-3.0-or-later
"""Project variables (plan 36; spec 2026-12-04 chat starts and variables, B; the owner, 4. 12.).

- A variable belongs to a project: a name (unique in it, case aside), a type (text, number, boolean, json), its
  production value and for UAT the same or its own, a comment (its origin and purpose), who made it and when.
  Never secret: members see the values, and so do runs' records (credentials hold secrets).
- Members of the project read them; its editors and owners change any; the person who made one changes and deletes
  their own, whatever their role now. Each change goes to the audit log, never with its value.
- The steps read a variable in the run's environment and write only the run's environment's value; a step that
  writes a variable that does not exist makes it, its comment naming the workflow. A run reads them when the person
  it acts for has a role in the project and writes them when an editor there (open_to; the owner, 13. 12.).

The functions write in the caller's session; the caller commits."""
from __future__ import annotations

import builtins
import dataclasses
import json
import re
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, authors, projects, roles
from .i18n_keys import N_
from .models import Project, ProjectVariable, User, Workflow, utcnow
from .principals import Viewer
from .projects import FieldProblem, Invalid, NotFound

TYPES = ("text", "number", "boolean", "json")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
MAX_COMMENT = 500
MAX_VALUE = 64 * 1024  # a value's JSON at most
BAD_NAME = N_("A name has letters, digits and _, starts with a letter or _, and has at most 64 characters.")
NAME_TAKEN = N_("Another variable of this project has this name.")
BAD_TYPE = N_("Choose a type.")
NOT_A_NUMBER = N_("Type a number.")
NOT_YES_OR_NO = N_("Type true or false.")
NOT_JSON = N_("Type valid JSON.")
TOO_LARGE = N_("A value has at most 64 KB.")
LONG_COMMENT = N_("A comment has at most 500 characters.")
# A run and the project's variables (the owner, 13. 12., after the audit of 12. 12.: somebody given one workflow read
# and wrote them all through a run): as a credential, they are for the person the run acts for
ACTS_FOR_NOBODY = N_("This run acts for nobody: the account that saved its version is gone, so the project's "
                     "variables are closed to it. Save the workflow again.")
NOT_THEIRS = {"read": N_("The person this run acts for has no role in the workflow's project: its variables are not "
                         "theirs to read."),
              "write": N_("The person this run acts for is no editor of the workflow's project: its variables are "
                          "not theirs to change.")}
MADE_BY_WORKFLOW = "Made by the workflow {name}."  # the comment of one a step made (in English, as the log's)
TRUE, FALSE = ("true", "yes", "1"), ("false", "no", "0")


@dataclasses.dataclass
class VariableRow:
    id: int
    name: str
    type: str
    production: Any
    uat: Any
    uat_same: bool
    comment: str
    created_by_name: str | None
    created_by_workflow_name: str | None
    created_at: datetime
    updated_by_name: str | None
    updated_at: datetime
    may_change: bool


def parse(kind: str, typed: Any, field: str) -> Any:
    """A value typed (a text of the page, or a step's value) as the type wants it; Invalid at `field`."""
    if kind not in TYPES:
        raise Invalid([FieldProblem("type", BAD_TYPE)])
    if kind == "text":
        value: Any = typed if isinstance(typed, str) else json.dumps(typed)
    elif kind == "number":
        if isinstance(typed, (int, float)) and not isinstance(typed, bool):
            value = typed
        elif re.fullmatch(r"[+-]?\d{1,40}", str(typed).strip()):  # a whole number keeps every digit (review)
            value = int(str(typed).strip())
        else:
            try:
                number = float(str(typed).strip())
            except ValueError:
                raise Invalid([FieldProblem(field, NOT_A_NUMBER)]) from None
            if number != number or number in (float("inf"), float("-inf")):
                raise Invalid([FieldProblem(field, NOT_A_NUMBER)])
            value = int(number) if number.is_integer() and "." not in str(typed) else number
    elif kind == "boolean":
        word = str(typed).strip().lower() if not isinstance(typed, bool) else ("true" if typed else "false")
        if word not in TRUE + FALSE:
            raise Invalid([FieldProblem(field, NOT_YES_OR_NO)])
        value = word in TRUE
    elif isinstance(typed, str):
        try:
            value = json.loads(typed)
        except ValueError:
            raise Invalid([FieldProblem(field, NOT_JSON)]) from None
    else:
        value = typed
    if len(json.dumps(value, default=str)) > MAX_VALUE:
        raise Invalid([FieldProblem(field, TOO_LARGE)])
    return value


def get(db: Session, variable_id: int) -> ProjectVariable:
    found = db.get(ProjectVariable, variable_id) if projects.known_id(variable_id) else None
    if found is None:
        raise NotFound()
    return found


def may_change(db: Session, viewer: Viewer, variable: ProjectVariable) -> bool:
    """An editor or owner of its project, or the person who made it (the owner, 4. 12.)."""
    project = db.get(Project, variable.project_id)
    role = roles.effective_role(db, viewer, project) if project is not None else None
    if role is None:
        return False
    return roles.at_least(role, "editor") or (isinstance(viewer, User) and variable.created_by == viewer.id)


def _names(db: Session, ids: set[int | None], model: Any) -> dict[int, str]:
    ids = {one for one in ids if one is not None}
    return dict(db.execute(select(model.id, model.name).where(model.id.in_(ids))).all()) if ids else {}


def list(db: Session, viewer: Viewer, project_id: int) -> builtins.list[VariableRow]:  # noqa: A001 - the verb
    """The variables of a project the viewer is a member of, by name."""
    project = projects.get_visible(db, viewer, project_id)
    roles.require(db, viewer, project, "viewer")
    found = db.scalars(select(ProjectVariable).where(ProjectVariable.project_id == project.id)
                       .order_by(ProjectVariable.name_key)).all()
    people = _names(db, {one.created_by for one in found} | {one.updated_by for one in found}, User)
    flows = _names(db, {one.created_by_workflow for one in found}, Workflow)
    return [VariableRow(id=one.id, name=one.name, type=one.type, production=one.production, uat=one.uat,
                        uat_same=one.uat_same, comment=one.comment, created_by_name=people.get(one.created_by),
                        created_by_workflow_name=flows.get(one.created_by_workflow), created_at=one.created_at,
                        updated_by_name=people.get(one.updated_by), updated_at=one.updated_at,
                        may_change=may_change(db, viewer, one)) for one in found]


def _name_problems(db: Session, project_id: int, name: str, except_id: int | None = None) -> builtins.list[FieldProblem]:
    if not NAME.fullmatch(name):
        return [FieldProblem("name", BAD_NAME)]
    taken = db.scalar(select(ProjectVariable.id).where(ProjectVariable.project_id == project_id,
                                                       ProjectVariable.name_key == name.lower()))
    return [FieldProblem("name", NAME_TAKEN)] if taken is not None and taken != except_id else []


def _values(kind: str, production: Any, uat: Any, uat_same: bool) -> tuple[Any, Any]:
    problems = []
    values = []
    for field, typed in (("production", production), ("uat", uat)):
        try:
            # none: UAT the same; a value left empty that is no text (one a UAT step made has no production value;
            # review of plans 34-36, I6)
            empty = typed is None or (kind != "text" and isinstance(typed, str) and not typed.strip())
            values.append(None if (field == "uat" and uat_same) or empty else parse(kind, typed, field))
        except Invalid as refused:
            problems += refused.problems
    if problems:
        raise Invalid(problems)
    return values[0], values[1]


def create(db: Session, actor: User, project_id: int, *, name: str, type: str, production: Any,  # noqa: A002
           uat: Any, uat_same: bool, comment: str, ip: str | None = None) -> ProjectVariable:
    """A new variable of the project (an editor and up)."""
    project = projects.get_visible(db, actor, project_id)
    roles.require(db, actor, project, "editor")
    name = (name or "").strip()
    problems = _name_problems(db, project.id, name)
    if len(comment or "") > MAX_COMMENT:
        problems.append(FieldProblem("comment", LONG_COMMENT))
    if problems:
        raise Invalid(problems)
    production, uat = _values(type, production, uat, uat_same)
    now = utcnow()
    variable = ProjectVariable(project_id=project.id, name=name, name_key=name.lower(), type=type,
                               production=production, uat=uat, uat_same=uat_same, comment=(comment or "").strip(),
                               created_by=actor.id, created_at=now, updated_by=actor.id, updated_at=now)
    db.add(variable)
    db.flush()
    audit.record(db, "variable.created", actor=actor, target_type="project", target_id=project.id,
                 details={"variable": name}, ip=ip)
    return variable


_KEEP = object()


def _changeable(db: Session, actor: User, variable_id: int) -> ProjectVariable:
    """The variable, when `actor` may change it; NotFound for no member of its project, Forbidden for one who may
    not."""
    variable = get(db, variable_id)
    if not may_change(db, actor, variable):
        if roles.effective_role(db, actor, db.get(Project, variable.project_id)) is None:
            raise NotFound()
        raise roles.Forbidden()
    return variable


def update(db: Session, actor: User, variable_id: int, *, name: Any = _KEEP, type: Any = _KEEP,  # noqa: A002
           production: Any = _KEEP, uat: Any = _KEEP, uat_same: Any = _KEEP, comment: Any = _KEEP,
           ip: str | None = None) -> ProjectVariable:
    """Change a variable (may_change); what is not given stays."""
    variable = _changeable(db, actor, variable_id)
    problems = []
    if name is not _KEEP:
        name = (name or "").strip()
        problems += _name_problems(db, variable.project_id, name, variable.id)
    if comment is not _KEEP and len(comment or "") > MAX_COMMENT:
        problems.append(FieldProblem("comment", LONG_COMMENT))
    if problems:
        raise Invalid(problems)
    kind = variable.type if type is _KEEP else type
    same = variable.uat_same if uat_same is _KEEP else bool(uat_same)
    new_production, new_uat = _values(kind, variable.production if production is _KEEP else production,
                                      variable.uat if uat is _KEEP else uat, same)
    if name is not _KEEP:
        variable.name, variable.name_key = name, name.lower()
    if comment is not _KEEP:
        variable.comment = (comment or "").strip()
    variable.type, variable.uat_same, variable.production, variable.uat = kind, same, new_production, new_uat
    variable.updated_by, variable.updated_at = actor.id, utcnow()
    db.flush()
    audit.record(db, "variable.changed", actor=actor, target_type="project", target_id=variable.project_id,
                 details={"variable": variable.name}, ip=ip)
    return variable


def delete(db: Session, actor: User, variable_id: int, *, ip: str | None = None) -> None:
    variable = _changeable(db, actor, variable_id)
    audit.record(db, "variable.deleted", actor=actor, target_type="project", target_id=variable.project_id,
                 details={"variable": variable.name}, ip=ip)
    db.delete(variable)
    db.flush()


def open_to(db: Session, person: Any, project_id: int, action: str = "read") -> bool:
    """Whether the project's variables are `person`'s to read (any role in the project, as the dialog Variables) or
    to write through a step (an editor and up, as making one there). For a run, the person it acts for; for the
    editor's preview and its list of names, who asks."""
    if isinstance(person, authors.Standing):  # a deleted author's version: the project, in the role kept (plan 82)
        role = person.role if person.project_id == project_id else None
    else:
        project = db.get(Project, project_id) if person is not None else None
        # an account turned off (a version's author): its own membership, no admin's reach (the review of plan 82)
        reach = roles.own_role if getattr(person, "disabled", False) else roles.effective_role
        role = reach(db, person, project) if project is not None else None
    return role is not None and (action == "read" or roles.at_least(role, "editor"))


def value_of(variable: ProjectVariable, environment: str) -> Any:
    return variable.production if environment == "production" or variable.uat_same else variable.uat


def read(db: Session, project_id: int, names: builtins.list[str], environment: str) -> dict[str, Any]:
    """The values of the project's variables `names` (none: all) in an environment, by name; unknown names left out."""
    query = select(ProjectVariable).where(ProjectVariable.project_id == project_id)
    if names:
        query = query.where(ProjectVariable.name_key.in_([one.lower() for one in names]))
    return {one.name: value_of(one, environment) for one in db.scalars(query.order_by(ProjectVariable.name_key))}


def write(db: Session, workflow: Workflow, name: str, value: Any, kind: str, environment: str, *,
          author_id: int | None) -> Any:
    """A step's write (plan 36): the value of the run's environment only (a UAT run never changes production's; the
    first UAT write of a variable with the same value as production gives UAT its own); a missing variable made,
    its comment naming the workflow. Invalid for a bad name or a value not of the type; the value stored."""
    name = (name or "").strip()
    variable = db.scalar(select(ProjectVariable).where(ProjectVariable.project_id == workflow.project_id,
                                                       ProjectVariable.name_key == name.lower()))
    now = utcnow()
    if variable is None:
        problems = _name_problems(db, workflow.project_id, name)
        if problems:
            raise Invalid(problems)
        stored = parse(kind, value, "value")
        variable = ProjectVariable(project_id=workflow.project_id, name=name, name_key=name.lower(), type=kind,
                                   production=stored if environment == "production" else None,
                                   uat=stored if environment != "production" else None,
                                   uat_same=environment == "production",
                                   comment=MADE_BY_WORKFLOW.format(name=workflow.name), created_by=author_id,
                                   created_by_workflow=workflow.id, created_at=now, updated_by=author_id,
                                   updated_at=now)
        db.add(variable)
        db.flush()
        return stored
    stored = parse(variable.type, value, "value")
    if environment == "production":
        variable.production = stored
    else:
        variable.uat, variable.uat_same = stored, False
    variable.updated_by, variable.updated_at = author_id, now
    db.flush()
    return stored
