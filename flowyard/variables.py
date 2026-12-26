# SPDX-License-Identifier: AGPL-3.0-or-later
"""Project variables (plan 36; spec 2026-12-04 chat starts and variables, B; the owner, 4. 12.).

- A variable belongs to a project: a name (unique in it, case aside), a type (text, number, boolean, json), its
  production value and for UAT the same or its own, a comment (its origin and purpose), who made it and when.
  Never secret: members see the values, and so do runs' records (credentials hold secrets).
- Members of the project read them; its editors and owners change any; the person who made one changes and deletes
  their own, whatever their role now. Each change by hand goes to the audit log, never with its value; what a step
  writes does not (its run keeps it).
- The steps read a variable in the run's environment and write only the run's environment's value; a step that
  writes a variable that does not exist makes it, its comment naming the workflow. A run reads them when the person
  it acts for has a role in the project and writes them when an editor there (open_to; the owner, 13. 12.).

The functions write in the caller's session; the caller commits."""
from __future__ import annotations

import builtins
import contextlib
import dataclasses
import json
import re
from collections.abc import Collection, Iterator
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, authors, projects, roles, strict_json
from .db import removed, savepoint
from .engine import StepFailed
from .engine.items import to_data
from .i18n_keys import N_
from .models import Project, ProjectVariable, User, Workflow, utcnow
from .principals import Viewer
from .projects import FieldProblem, Invalid, NotFound
from .text_keys import LINE_BREAKS, has_control_characters, one_line_break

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
ODD_COMMENT = N_("A comment has no control characters.")
LONG_COMMENT = N_("A comment has at most 500 characters.")
CHANGED_SINCE = N_("A workflow has changed it meanwhile: it is now {value}. Save again to put yours in its place.")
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
    may_change: bool


def as_text(kind: str, value: Any) -> str:
    """A value as the form shows it, and as it is typed there; "" for none."""
    if value is None:
        return ""
    return value if kind == "text" else json.dumps(value, ensure_ascii=False)


def parse(kind: str, typed: Any, field: str) -> Any:
    """A value typed (a text of the page, or a step's value) as the type wants it; Invalid at `field`."""
    if kind not in TYPES:
        raise Invalid([FieldProblem("type", BAD_TYPE)])
    if kind == "text":
        value: Any = typed if isinstance(typed, str) else json.dumps(typed, ensure_ascii=False)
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
    else:
        try:
            value = to_data(strict_json.loads(typed) if isinstance(typed, str) else typed)  # as deep as a run's data
        except ValueError:
            raise Invalid([FieldProblem(field, NOT_JSON)]) from None
        except StepFailed as failed:
            raise Invalid([FieldProblem(field, failed.message, failed.values)]) from None
    if len(json.dumps(value, default=str)) > MAX_VALUE:
        raise Invalid([FieldProblem(field, TOO_LARGE)])
    return value


def get(db: Session, variable_id: int) -> ProjectVariable:
    found = projects.by_id(db, ProjectVariable, variable_id)
    if found is None:
        raise NotFound()
    return found


def _may_change(role: str | None, viewer: Viewer, variable: ProjectVariable) -> bool:
    """An editor or owner of its project (`role`), or the person who made it (the owner, 4. 12.)."""
    return roles.at_least(role, "editor") or (isinstance(viewer, User) and variable.created_by == viewer.id)


def _names(db: Session, ids: set[int | None], model: Any, *where: Any) -> dict[int, str]:
    ids = {one for one in ids if one is not None}
    return dict(db.execute(select(model.id, model.name).where(model.id.in_(ids), *where)).all()) if ids else {}


def list(db: Session, viewer: Viewer, project_id: int) -> builtins.list[VariableRow]:  # noqa: A001 - the verb
    """The variables of a project the viewer is a member of, by name."""
    project = projects.get_visible(db, viewer, project_id)
    role = roles.effective_role(db, viewer, project)
    found = db.scalars(select(ProjectVariable).where(ProjectVariable.project_id == project.id)
                       .order_by(ProjectVariable.name_key)).all()
    people = _names(db, {one.created_by for one in found}, User)
    # only one that is still in the project: moved elsewhere, its name is its new project's (audit of 24. 12.)
    flows = _names(db, {one.created_by_workflow for one in found}, Workflow, Workflow.project_id == project.id)
    return [VariableRow(id=one.id, name=one.name, type=one.type, production=one.production, uat=one.uat,
                        uat_same=one.uat_same, comment=one.comment, created_by_name=people.get(one.created_by),
                        created_by_workflow_name=flows.get(one.created_by_workflow),
                        may_change=_may_change(role, viewer, one)) for one in found]


def _name_problems(db: Session, project_id: int, name: str, except_id: int | None = None) -> builtins.list[FieldProblem]:
    if not NAME.fullmatch(name):
        return [FieldProblem("name", BAD_NAME)]
    taken = db.scalar(select(ProjectVariable.id).where(ProjectVariable.project_id == project_id,
                                                       ProjectVariable.name_key == name.lower()))
    return [FieldProblem("name", NAME_TAKEN)] if taken is not None and taken != except_id else []


def _comment(comment: str | None) -> tuple[str, builtins.list[FieldProblem]]:
    comment = one_line_break(comment or "").strip()
    if len(comment) > MAX_COMMENT:
        return comment, [FieldProblem("comment", LONG_COMMENT)]
    odd = has_control_characters(comment, allowed=LINE_BREAKS)
    return comment, [FieldProblem("comment", ODD_COMMENT)] if odd else []


def _values(kind: str, production: Any, uat: Any, uat_same: bool, kept: Collection[str] = ()) -> tuple[Any, Any]:
    """The values of the type `kind` typed for both; `kept`: those that are such values already."""
    problems = []
    values = []
    for field, typed in (("production", production), ("uat", uat)):
        # none: UAT the same; a value left empty that is no text (one a UAT step made has no production value;
        # review of plans 34-36, I6)
        left_empty = kind != "text" and field not in kept and isinstance(typed, str) and not typed.strip()
        if left_empty or (field == "uat" and uat_same):
            typed = None
        try:
            values.append(typed if typed is None or field in kept else parse(kind, typed, field))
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
    comment, problems = _comment(comment)
    problems += _name_problems(db, project.id, name)
    if problems:
        raise Invalid(problems)
    production, uat = _values(type, production, uat, uat_same)
    now = utcnow()
    variable = ProjectVariable(project_id=project.id, name=name, name_key=name.lower(), type=type,
                               production=production, uat=uat, uat_same=uat_same, comment=comment,
                               created_by=actor.id, created_at=now, updated_by=actor.id, updated_at=now)
    with _one_name(db, (Project, project.id)):
        db.add(variable)
        db.flush()
    audit.record(db, "variable.created", actor=actor, target_type="project", target_id=project.id,
                 details={"variable": name}, ip=ip)
    return variable


KEEP = object()


@contextlib.contextmanager
def _one_name(db: Session, *rows: tuple[builtins.type, int]) -> Iterator[None]:
    """The write of a name: taken by another request since the check, or one of `rows` gone meanwhile."""
    try:
        with projects.not_found_if_gone(db, *rows):
            yield
    except IntegrityError:
        raise Invalid([FieldProblem("name", NAME_TAKEN)]) from None


def _changeable(db: Session, actor: User, variable_id: int) -> ProjectVariable:
    """The variable, when `actor` may change it; NotFound for who does not see its project (nobody sees one in the
    trash), Forbidden for one who may not."""
    variable = get(db, variable_id)
    role = roles.effective_role(db, actor, projects.get_visible(db, actor, variable.project_id))
    if not _may_change(role, actor, variable):
        raise roles.Forbidden()
    return variable


def _typed_anew(variable: ProjectVariable, field: str, typed: Any, shown: Any) -> Any:
    """What the person typed over the value their form showed; KEEP for one they left as it was: the runs may have
    written it since, and a mended comment put the old value back (audit of 24. 12. 2026). UAT given a value of its own
    has what stands there, though it is empty."""
    if typed is KEEP or shown is None or field == "uat" and variable.uat_same:
        return typed
    if one_line_break(str(typed)) == one_line_break(shown):
        return KEEP
    now = as_text(variable.type, getattr(variable, field))
    if one_line_break(now) != one_line_break(shown):
        raise Invalid([FieldProblem(field, CHANGED_SINCE, {"value": now if len(now) <= 100 else now[:100] + "…"})])
    return typed


def update(db: Session, actor: User, variable_id: int, *, name: Any = KEEP, type: Any = KEEP,  # noqa: A002
           production: Any = KEEP, uat: Any = KEEP, uat_same: Any = KEEP, comment: Any = KEEP,
           shown: dict[str, str] | None = None, ip: str | None = None) -> bool:
    """Change a variable (_may_change); what is not given stays. `shown`: the values as the person's form showed them,
    so only what they changed is written. Whether anything changed."""
    variable = _changeable(db, actor, variable_id)
    name = variable.name if name is KEEP else (name or "").strip()
    comment, problems = (variable.comment, []) if comment is KEEP else _comment(comment)
    problems += _name_problems(db, variable.project_id, name, variable.id)
    if problems:
        raise Invalid(problems)
    values = {field: _typed_anew(variable, field, typed, (shown or {}).get(field))
              for field, typed in (("production", production), ("uat", uat))}
    kept = [field for field, typed in values.items() if typed is KEEP]
    kind = variable.type if type is KEEP else type
    for field in kept:  # of another type from now on: as its text says
        value = getattr(variable, field)
        values[field] = value if kind == variable.type else as_text(variable.type, value)
    same = variable.uat_same if uat_same is KEEP else bool(uat_same)
    new_production, new_uat = _values(kind, **values, uat_same=same, kept=kept if kind == variable.type else ())
    after = {"name": name, "name_key": name.lower(), "comment": comment, "type": kind, "uat_same": same,
             "production": new_production, "uat": new_uat}
    if all(strict_json.same(getattr(variable, field), value) for field, value in after.items()):
        return False
    with _one_name(db, (ProjectVariable, variable.id)):
        for field, value in after.items():
            setattr(variable, field, value)
        variable.updated_by, variable.updated_at = actor.id, utcnow()
        db.flush()
    audit.record(db, "variable.changed", actor=actor, target_type="project", target_id=variable.project_id,
                 details={"variable": variable.name}, ip=ip)
    return True


def delete(db: Session, actor: User, variable_id: int, *, ip: str | None = None) -> None:
    variable = _changeable(db, actor, variable_id)
    if not removed(db, variable):
        raise NotFound()
    audit.record(db, "variable.deleted", actor=actor, target_type="project", target_id=variable.project_id,
                 details={"variable": variable.name}, ip=ip)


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
    of_the_name = select(ProjectVariable).where(ProjectVariable.project_id == workflow.project_id,
                                                ProjectVariable.name_key == name.lower())
    variable, now = db.scalar(of_the_name), utcnow()
    if variable is None:
        if not NAME.fullmatch(name):
            raise Invalid([FieldProblem("name", BAD_NAME)])
        stored = parse(kind, value, "value")
        made = ProjectVariable(project_id=workflow.project_id, name=name, name_key=name.lower(), type=kind,
                               production=stored if environment == "production" else None,
                               uat=stored if environment != "production" else None,
                               uat_same=environment == "production",
                               comment=MADE_BY_WORKFLOW.format(name=workflow.name), created_by=author_id,
                               created_by_workflow=workflow.id, created_at=now, updated_by=author_id, updated_at=now)
        try:
            with savepoint(db):
                db.add(made)
                db.flush()
            return stored
        except IntegrityError:  # another run made it meanwhile (two calls of one webhook): this one changes it
            variable = db.scalar(of_the_name)
            if variable is None:
                raise
    stored = parse(variable.type, value, "value")
    if environment == "production":
        variable.production = stored
    else:
        variable.uat, variable.uat_same = stored, False
    variable.updated_by, variable.updated_at = author_id, now
    db.flush()
    return stored
