# SPDX-License-Identifier: AGPL-3.0-or-later
"""People and groups, each with a role: the members of a project (flowyard.project_members) and the grants of one
workflow (flowyard.workflow_members), one set of rules over two tables.

As in users_admin.directory (R16), a disabled account is there only for an admin of the instance, who reads it marked:
for anybody else the list leaves it out, so it tells no state, and naming one by its id gets what an unknown id gets
(MEMBER_UNKNOWN when adding, NotFound for its row), without its name.

Every change records its audit event ("project.member_added", "workflow.member_role_changed" and so on) in the caller's
transaction; a change to the same role records nothing. A refused change is Invalid at the field "role", or at the key
that named who is added: "user_id" or "group_id" ("user_id" when none or both did), as an API client sends them."""
from __future__ import annotations

import builtins
import dataclasses
from typing import Any, Literal

from sqlalchemy import exists, or_, select
from sqlalchemy import delete as delete_rows
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, projects, roles
from .i18n_keys import N_
from .models import Group, Project, ProjectMember, User, Workflow, WorkflowMember
from .principals import Viewer
from .projects import FieldProblem, Invalid, NotFound
from .text_keys import by_name

CHOOSE_MEMBER = N_("Choose a user or a group.")
MEMBER_UNKNOWN = N_("This user or group does not exist.")
ROLE_UNKNOWN = N_("Choose one of the roles.")

Row = ProjectMember | WorkflowMember


@dataclasses.dataclass(frozen=True)
class Member:
    """One entry of a list: the id of its row, a user or a group (principal_id is the user's or the group's id), their
    name and the role; `disabled`, whether a person's account is disabled, is told only to an admin of the instance
    (R16), None for anybody else and for a group."""

    id: int
    kind: Literal["user", "group"]
    principal_id: int
    name: str
    role: str
    disabled: bool | None = None


def name_of(db: Session, actor: User, *, user_id: int | None, group_id: int | None) -> str | None:
    """The name of the user or group; None when there is no such one, nor a disabled account for an actor who is no
    admin of the instance (R16)."""
    model, principal_id = (User, user_id) if user_id is not None else (Group, group_id)
    if not projects.known_id(principal_id):
        return None
    query = select(model.name).where(model.id == principal_id)
    if model is User and not projects.is_admin(actor):
        query = query.where(User.disabled.is_(False))
    return db.scalar(query)


def known_role(role: str) -> None:
    if role not in roles.ROLES:
        raise Invalid([FieldProblem("role", ROLE_UNKNOWN)])


@dataclasses.dataclass(frozen=True)
class Rows:
    """The member rows of every `parent` ("project" or "workflow" in the audit log); `already`: what adding somebody
    twice says. Who may read and who may change them, its module asks."""

    kind: Literal["project", "workflow"]
    parent: type[Project] | type[Workflow]
    table: type[ProjectMember] | type[WorkflowMember]
    already: str

    def _of(self, parent_id: int) -> Any:
        return getattr(self.table, f"{self.kind}_id") == parent_id

    def _entries(self, db: Session, viewer: Viewer, which: Any) -> builtins.list[Member]:
        full = projects.is_admin(viewer)
        query = (select(self.table, User.name, Group.name, User.disabled).outerjoin(User, User.id == self.table.user_id)
                 .outerjoin(Group, Group.id == self.table.group_id).where(which))
        return [Member(row.id, "user", row.user_id, user_name or "", row.role, bool(disabled) if full else None)
                if row.user_id is not None else Member(row.id, "group", row.group_id, group_name or "", row.role)
                for row, user_name, group_name, disabled in db.execute(query)]

    def _entry(self, db: Session, viewer: Viewer, row: Row) -> Member:
        found = self._entries(db, viewer, self.table.id == row.id)
        if not found:  # taken out meanwhile
            raise NotFound()
        return found[0]

    def list(self, db: Session, viewer: Viewer, parent_id: int) -> builtins.list[Member]:
        """People by name, then groups by name; the disabled accounts only for an admin of the instance (R16)."""
        which = self._of(parent_id)
        if not projects.is_admin(viewer):
            which &= or_(self.table.user_id.is_(None), User.disabled.is_(False))
        return sorted(by_name(self._entries(db, viewer, which)), key=lambda member: member.kind != "user")

    def get(self, db: Session, actor: User, parent_id: int, member_id: int) -> Row:
        """A row of this parent, read afresh; NotFound for any other id, and for that of a disabled account when the
        actor is no admin of the instance (R16)."""
        row = None
        if projects.known_id(member_id):
            query = select(self.table).where(self.table.id == member_id, self._of(parent_id))
            if not projects.is_admin(actor):
                query = query.where(~exists().where(User.id == self.table.user_id, User.disabled.is_(True)))
            row = db.scalar(query.execution_options(populate_existing=True))
        if row is None:
            raise NotFound()
        return row

    def _is_there(self, db: Session, parent_id: int, *, user_id: int | None, group_id: int | None) -> bool:
        who = self.table.user_id == user_id if user_id is not None else self.table.group_id == group_id
        return db.scalar(select(exists().where(self._of(parent_id), who)))

    def add(self, db: Session, actor: User, parent_id: int, *, user_id: int | None, group_id: int | None, role: str,
            ip: str | None, **more: Any) -> Member:
        """A user or a group (exactly one) in `role`; `more`: other columns of the table."""
        who = {"user_id": user_id, "group_id": group_id}
        field = "group_id" if group_id is not None and user_id is None else "user_id"
        problems = []
        if (user_id is None) == (group_id is None):
            problems.append(FieldProblem(field, CHOOSE_MEMBER))
        elif name_of(db, actor, **who) is None:
            problems.append(FieldProblem(field, MEMBER_UNKNOWN))
        elif self._is_there(db, parent_id, **who):
            problems.append(FieldProblem(field, self.already))
        if role not in roles.ROLES:
            problems.append(FieldProblem("role", ROLE_UNKNOWN))
        if problems:
            raise Invalid(problems)
        row = self.table(**{f"{self.kind}_id": parent_id}, **who, role=role, **more)
        try:
            with projects.not_found_if_gone(db, (self.parent, parent_id)):
                db.add(row)
                db.flush()
        except IntegrityError:  # another request added them meanwhile, or deleted the user or group
            raise Invalid([FieldProblem(field, MEMBER_UNKNOWN if name_of(db, actor, **who) is None else self.already)]) \
                from None
        member = self._entry(db, actor, row)
        self._record(db, "member_added", actor, parent_id, member, ip, role=role)
        return member

    def change_role(self, db: Session, actor: User, parent_id: int, row: Row, role: str, *, ip: str | None) -> Member:
        old = row.role
        if old == role:
            return self._entry(db, actor, row)
        with projects.not_found_if_gone(db, (self.table, row.id)):
            row.role = role
            db.flush()
        member = self._entry(db, actor, row)
        self._record(db, "member_role_changed", actor, parent_id, member, ip, **{"from": old, "to": role})
        return member

    def remove(self, db: Session, actor: User, parent_id: int, row: Row, *, ip: str | None) -> None:
        member = self._entry(db, actor, row)
        if not db.execute(delete_rows(self.table).where(self.table.id == member.id)).rowcount:
            raise NotFound()
        self._record(db, "member_removed", actor, parent_id, member, ip, role=member.role)

    def _record(self, db: Session, action: str, actor: User, parent_id: int, member: Member, ip: str | None,
                **more: Any) -> None:
        audit.record(db, f"{self.kind}.{action}", actor=actor, target_type=self.kind, target_id=parent_id, ip=ip,
                     details={"member_id": member.id, "kind": member.kind, "principal_id": member.principal_id,
                              "name": member.name, **more})
