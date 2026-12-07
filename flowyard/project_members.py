# SPDX-License-Identifier: AGPL-3.0-or-later
"""The members of a project: people and groups, each with a role (design of users and API keys,
R4 and R6).

Every member of a project reads its members; only an owner of the project (an admin of
the instance is one of every project) adds, changes and removes them: roles.Forbidden for a lower
role, projects.NotFound for who does not see the project. A personal project takes no members, it
is its owner's alone. As in users_admin.directory (R16), a disabled account is a member only for
an admin of the instance, who read it marked: for anybody else the list leaves it out,
so it tells no state, and naming one by its id gets what an unknown id gets (MEMBER_UNKNOWN when
adding, NotFound for its member row), without its name.

A team project always keeps at least one active direct owner (R6): a person in the role owner,
not a group and not a disabled account. A change or removal of a member first locks every direct
owner of the project and the member itself, ORDER BY id (the order of R14, after the users), then
reads them again: two requests that would each take away one of the last two owners run one after
the other, and the second is refused.

Every change records its audit event (project.member_added, project.member_role_changed,
project.member_removed) in the caller's transaction; a change to the same role records nothing.
A refused change is Invalid at the field "role", or at the key that named who is added: "user_id" or
"group_id" ("user_id" when none or both did), as an API client sends them."""
from __future__ import annotations

import builtins
import dataclasses
from typing import Any, Literal

from sqlalchemy import ColumnElement, and_, exists, or_, select, update
from sqlalchemy import delete as delete_rows
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, projects, roles
from .i18n_keys import N_
from .models import Group, Project, ProjectMember, User, WorkflowMember
from .principals import Viewer
from .projects import FieldProblem, Invalid, NotFound
from .text_keys import fold

PERSONAL_NO_MEMBERS = N_("A personal project cannot have other members.")
CHOOSE_MEMBER = N_("Choose a user or a group.")
MEMBER_UNKNOWN = N_("This user or group does not exist.")
ALREADY_MEMBER = N_("Already a member of the project.")
ROLE_UNKNOWN = N_("Choose one of the roles.")
LAST_OWNER = N_("The project must keep at least one owner.")


@dataclasses.dataclass(frozen=True)
class Member:
    """One entry of a project's members: the id of its row, a user or a group (principal_id is the
    user's or the group's id), their name and the role; `disabled`, whether a person's account is
    disabled, is told only to an admin of the instance (R16), None for anybody else and
    for a group."""

    id: int
    kind: Literal["user", "group"]
    principal_id: int
    name: str
    role: str
    disabled: bool | None = None


def _with_names():
    return (select(ProjectMember, User.name, Group.name, User.disabled)
            .outerjoin(User, User.id == ProjectMember.user_id).outerjoin(Group, Group.id == ProjectMember.group_id))


def member_entry(row: ProjectMember | WorkflowMember, user_name: str | None, group_name: str | None,
                 disabled: bool | None, *, full: bool) -> Member:
    """The entry of a row (of a project's members or a workflow's grants); `full`: for an admin of the instance, who
    reads a person's state."""
    if row.user_id is not None:
        return Member(row.id, "user", row.user_id, user_name or "", row.role, bool(disabled) if full else None)
    return Member(row.id, "group", row.group_id, group_name or "", row.role)


def _as_member(db: Session, viewer: Viewer, row: ProjectMember) -> Member:
    return member_entry(*db.execute(_with_names().where(ProjectMember.id == row.id)).one(), full=projects.is_admin(viewer))


def list_position(member: Member) -> tuple:
    """People first, then groups, each by the folded name (in Python: the names sort differently
    on the two databases)."""
    return member.kind != "user", fold(member.name), member.name, member.id


def list(db: Session, viewer: Viewer, project_id: int) -> builtins.list[Member]:  # noqa: A001 - the module's verb
    """The members of a project the viewer sees, people by name, then groups by name; a personal
    project has none (it belongs to its owner, who is no member row). The disabled accounts only
    for an admin of the instance (R16)."""
    project = projects.get_visible(db, viewer, project_id)
    roles.require(db, viewer, project, "viewer")
    if project.kind != "team":
        return []
    full = projects.is_admin(viewer)
    query = _with_names().where(ProjectMember.project_id == project.id)
    if not full:
        query = query.where(or_(ProjectMember.user_id.is_(None), User.disabled.is_(False)))
    return sorted((member_entry(*row, full=full) for row in db.execute(query)), key=list_position)


# --- checks ---------------------------------------------------------------------------------------

def _managed(db: Session, actor: User, project_id: int) -> Project:
    """The project whose members the actor, an owner of it, is about to change."""
    project = projects.get_visible(db, actor, project_id)
    roles.require(db, actor, project, "owner")
    return project


def _row(db: Session, actor: User, project_id: int, member_id: int) -> ProjectMember:
    """The member row of this project, read afresh; NotFound for any other id, and for the row of a
    disabled account when the actor is no admin of the instance (R16)."""
    row = None
    if projects.known_id(member_id):
        query = select(ProjectMember).where(ProjectMember.id == member_id, ProjectMember.project_id == project_id)
        if not projects.is_admin(actor):
            query = query.where(~exists().where(User.id == ProjectMember.user_id, User.disabled.is_(True)))
        row = db.scalar(query.execution_options(populate_existing=True))
    if row is None:
        raise NotFound()
    return row


def principal_name(db: Session, actor: User, *, user_id: int | None, group_id: int | None) -> str | None:
    """The name of the user or group; None when there is no such one, nor a disabled account for an
    actor who is no admin of the instance (R16)."""
    model, principal_id = (User, user_id) if user_id is not None else (Group, group_id)
    if not projects.known_id(principal_id):
        return None
    query = select(model.name).where(model.id == principal_id)
    if model is User and not projects.is_admin(actor):
        query = query.where(User.disabled.is_(False))
    return db.scalar(query)


def _is_member(db: Session, project_id: int, *, user_id: int | None, group_id: int | None) -> bool:
    who = ProjectMember.user_id == user_id if user_id is not None else ProjectMember.group_id == group_id
    return db.scalar(select(exists().where(ProjectMember.project_id == project_id, who)))


def who_field(*, group_id: int | None) -> str:
    """The field of a problem about who is added: the key that named them (user_id when none did)."""
    return "group_id" if group_id is not None else "user_id"


def _addition_problems(db: Session, actor: User, project_id: int, *, user_id: int | None, group_id: int | None,
                       role: str) -> list[FieldProblem]:
    problems = []
    if (user_id is None) == (group_id is None):
        problems.append(FieldProblem("user_id", CHOOSE_MEMBER))
    elif principal_name(db, actor, user_id=user_id, group_id=group_id) is None:
        problems.append(FieldProblem(who_field(group_id=group_id), MEMBER_UNKNOWN))
    elif _is_member(db, project_id, user_id=user_id, group_id=group_id):
        problems.append(FieldProblem(who_field(group_id=group_id), ALREADY_MEMBER))
    if role not in roles.ROLES:
        problems.append(FieldProblem("role", ROLE_UNKNOWN))
    return problems


def _owners_and(project_id: int, member_id: int) -> ColumnElement[bool]:
    """The direct owners of the project and the member, as a condition on ProjectMember."""
    direct_owner = and_(ProjectMember.role == "owner", ProjectMember.user_id.is_not(None))
    return and_(ProjectMember.project_id == project_id, or_(direct_owner, ProjectMember.id == member_id))


def _lock_owners(db: Session, project_id: int, member_id: int) -> None:
    """Lock every direct owner of the project and the member, by id, until the transaction ends.

    PostgreSQL: SELECT ... ORDER BY id FOR UPDATE. SQLite: its SELECTs lock nothing (see
    db.lock_row), so a no-op UPDATE of the rows first takes the database's write lock."""
    rows = _owners_and(project_id, member_id)
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(ProjectMember).where(rows).values(id=ProjectMember.id)
                   .execution_options(synchronize_session=False))
    db.execute(select(ProjectMember.id).where(rows).order_by(ProjectMember.id).with_for_update())


def active_owners(db: Session, project_id: int) -> set[int]:
    """The ids of the member rows that keep the project owned (R6): people, not disabled, owners.
    The dialog Members offers the only one of them neither another role nor Remove."""
    return set(db.scalars(select(ProjectMember.id).join(User, User.id == ProjectMember.user_id).where(
        ProjectMember.project_id == project_id, ProjectMember.role == "owner", User.disabled.is_(False))))


def _locked_row(db: Session, actor: User, project_id: int, member_id: int, *, field: str | None) -> ProjectMember:
    """The member about to change or go, locked with the project's owners and read again (NotFound
    when it went meanwhile); Invalid at `field` when it is the project's last active owner."""
    _lock_owners(db, project_id, member_id)
    row = _row(db, actor, project_id, member_id)
    if active_owners(db, project_id) == {row.id}:
        raise Invalid([FieldProblem(field, LAST_OWNER)])
    return row


def member_details(member: Member, **more: Any) -> dict[str, Any]:
    return {"member_id": member.id, "kind": member.kind, "principal_id": member.principal_id, "name": member.name,
            **more}


# --- changes --------------------------------------------------------------------------------------

def add(db: Session, actor: User, project_id: int, *, user_id: int | None = None, group_id: int | None = None,
        role: str, ip: str | None = None) -> Member:
    """Add a user or a group (exactly one) to a team project in `role`."""
    project = _managed(db, actor, project_id)
    if project.kind != "team":
        raise Invalid([FieldProblem(None, PERSONAL_NO_MEMBERS)])
    problems = _addition_problems(db, actor, project.id, user_id=user_id, group_id=group_id, role=role)
    if problems:
        raise Invalid(problems)
    row = ProjectMember(project_id=project.id, user_id=user_id, group_id=group_id, role=role)
    try:
        with projects.not_found_if_gone(db, (Project, project.id)):
            db.add(row)
            db.flush()
    except IntegrityError:  # another request added them meanwhile, or deleted the user or group
        gone = principal_name(db, actor, user_id=user_id, group_id=group_id) is None
        raise Invalid([FieldProblem(who_field(group_id=group_id), MEMBER_UNKNOWN if gone else ALREADY_MEMBER)]) \
            from None
    member = _as_member(db, actor, row)
    audit.record(db, "project.member_added", actor=actor, target_type="project", target_id=project.id,
                 details=member_details(member, role=role), ip=ip)
    return member


def change_role(db: Session, actor: User, project_id: int, member_id: int, role: str, *,
                ip: str | None = None) -> Member:
    """Give a member another role; the last active owner keeps theirs (R6)."""
    project = _managed(db, actor, project_id)
    row = _row(db, actor, project.id, member_id)
    if role not in roles.ROLES:
        raise Invalid([FieldProblem("role", ROLE_UNKNOWN)])
    if role != "owner":  # to owner: one more owner, nothing to keep
        row = _locked_row(db, actor, project.id, member_id, field="role")
    old = row.role
    if old == role:
        return _as_member(db, actor, row)
    with projects.not_found_if_gone(db, (ProjectMember, row.id)):
        row.role = role
        db.flush()
    member = _as_member(db, actor, row)
    audit.record(db, "project.member_role_changed", actor=actor, target_type="project", target_id=project.id,
                 details=member_details(member, **{"from": old, "to": role}), ip=ip)
    return member


def remove(db: Session, actor: User, project_id: int, member_id: int, *, ip: str | None = None) -> None:
    """Take a member out of the project; the last active owner stays (R6)."""
    project = _managed(db, actor, project_id)
    _row(db, actor, project.id, member_id)
    row = _locked_row(db, actor, project.id, member_id, field=None)
    member = _as_member(db, actor, row)
    if not db.execute(delete_rows(ProjectMember).where(ProjectMember.id == row.id)).rowcount:
        raise NotFound()
    audit.record(db, "project.member_removed", actor=actor, target_type="project", target_id=project.id,
                 details=member_details(member, role=member.role), ip=ip)
