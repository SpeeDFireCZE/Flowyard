# SPDX-License-Identifier: AGPL-3.0-or-later
"""The members of a project: people and groups, each with a role (design of users and API keys,
R4 and R6; the rules it shares with the grants of a workflow are in flowyard.membership).

Every member of a project reads its members; only an owner of the project (an admin of
the instance is one of every project) adds, changes and removes them: roles.Forbidden for a lower
role, projects.NotFound for who does not see the project. A personal project takes no members, it
is its owner's alone.

A team project always keeps at least one active direct owner (R6): a person in the role owner,
not a group and not a disabled account. A change or removal of a member first locks every direct
owner of the project and the member itself, ORDER BY id (the order of R14, after the users), then
reads them again: two requests that would each take away one of the last two owners run one after
the other, and the second is refused."""
from __future__ import annotations

import builtins

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from . import membership, projects, roles
from .db import begin_writing
from .i18n_keys import N_
from .membership import Member
from .models import Project, ProjectMember, User
from .principals import Viewer
from .projects import FieldProblem, Invalid

PERSONAL_NO_MEMBERS = N_("A personal project cannot have other members.")
LAST_OWNER = N_("The project must keep at least one owner.")
ROWS = membership.Rows("project", Project, ProjectMember, already=N_("Already a member of the project."))


def list(db: Session, viewer: Viewer, project_id: int) -> builtins.list[Member]:  # noqa: A001 - the module's verb
    """The members of a project the viewer sees, people by name, then groups by name; a personal
    project has none (it belongs to its owner, who is no member row)."""
    project = projects.get_visible(db, viewer, project_id)
    return ROWS.list(db, viewer, project.id) if project.kind == "team" else []


# --- checks ---------------------------------------------------------------------------------------

def _managed(db: Session, actor: User, project_id: int) -> Project:
    """The project whose members the actor, an owner of it, is about to change."""
    project = projects.get_visible(db, actor, project_id)
    roles.require(db, actor, project, "owner")
    return project


def _lock_owners(db: Session, project_id: int, member_id: int) -> None:
    """Lock every direct owner of the project and the member, by id, until the transaction ends."""
    begin_writing(db)
    direct_owner = and_(ProjectMember.role == "owner", ProjectMember.user_id.is_not(None))
    db.execute(select(ProjectMember.id).where(
        ProjectMember.project_id == project_id, or_(direct_owner, ProjectMember.id == member_id))
        .order_by(ProjectMember.id).with_for_update())


def active_owners(db: Session, project_id: int) -> set[int]:
    """The ids of the member rows that keep the project owned (R6): people, not disabled, owners.
    The dialog Members offers the only one of them neither another role nor Remove."""
    return set(db.scalars(select(ProjectMember.id).join(User, User.id == ProjectMember.user_id).where(
        ProjectMember.project_id == project_id, ProjectMember.role == "owner", User.disabled.is_(False))))


def _locked_row(db: Session, actor: User, project_id: int, member_id: int, *, field: str | None) -> ProjectMember:
    """The member about to change or go, locked with the project's owners and read again (NotFound
    when it went meanwhile, or the actor did); Invalid at `field` when it is the project's last active owner."""
    _lock_owners(db, project_id, member_id)
    _managed(db, actor, project_id)  # an owner taken out while the request waited changes nobody any more
    row = ROWS.get(db, actor, project_id, member_id)
    if active_owners(db, project_id) == {row.id}:
        raise Invalid([FieldProblem(field, LAST_OWNER)])
    return row


# --- changes --------------------------------------------------------------------------------------

def add(db: Session, actor: User, project_id: int, *, user_id: int | None = None, group_id: int | None = None,
        role: str, ip: str | None = None) -> Member:
    """Add a user or a group (exactly one) to a team project in `role`."""
    project = _managed(db, actor, project_id)
    if project.kind != "team":
        raise Invalid([FieldProblem(None, PERSONAL_NO_MEMBERS)])
    return ROWS.add(db, actor, project.id, user_id=user_id, group_id=group_id, role=role, ip=ip)


def change_role(db: Session, actor: User, project_id: int, member_id: int, role: str, *,
                ip: str | None = None) -> Member:
    """Give a member another role; the last active owner keeps theirs (R6)."""
    project = _managed(db, actor, project_id)
    row = ROWS.get(db, actor, project.id, member_id)
    membership.known_role(role)
    if role != "owner":  # to owner: one more owner, nothing to keep
        row = _locked_row(db, actor, project.id, member_id, field="role")
    return ROWS.change_role(db, actor, project.id, row, role, ip=ip)


def remove(db: Session, actor: User, project_id: int, member_id: int, *, ip: str | None = None) -> None:
    """Take a member out of the project; the last active owner stays (R6)."""
    project = _managed(db, actor, project_id)
    ROWS.get(db, actor, project.id, member_id)
    ROWS.remove(db, actor, project.id, _locked_row(db, actor, project.id, member_id, field=None), ip=ip)
