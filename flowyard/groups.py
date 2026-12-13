# SPDX-License-Identifier: AGPL-3.0-or-later
"""Groups of users (design of users and API keys, R4, R8 and R16). A group can be a member of a
project, so its users get the group's role there at once, and it decides whether its users may
have API keys of their own (may_have_api_keys).

Only an admin of the instance (not a disabled one) creates, changes and deletes groups
and chooses their members: roles.Forbidden with GROUPS_FORBIDDEN for anybody else, before any
lookup. Anybody else, a service key included, reads only the ids and names of the groups, which
choosing the members of a project needs; their details and members only the admins
read (MEMBERS_HIDDEN).

A group's name is unique regardless of case and accents: groups.name_key holds text_keys.fold(name)
under a unique key, which also decides between two requests at once. Deleting a group takes its
members and its memberships of projects with it (ON DELETE CASCADE). A group never keeps a project
owned (R6 counts people only), so no removal has anything to keep.

Every change records its audit event in the caller's transaction, target "group":
- group.created {name, api_access};
- group.updated {name, changed, from_name (renamed), api_access (its new value, when changed)};
- group.deleted {name, members, projects} (how many users and projects it had);
- group.member_added and group.member_removed {user_id, name}.
"api_access" is may_have_api_keys: an audit detail may not have "key" in its name. A change to
the same records nothing. A refused change is Invalid at its field: "name", "description" or
"user_id"."""
# Adapted from the prototype (spike/flowyard_spike/groups.py, same author): the checks of a group's
# name and description, and the members added and removed with their audit events.
from __future__ import annotations

import builtins
import dataclasses
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy import delete as delete_rows
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, projects
from .db import savepoint
from .i18n_keys import N_
from .models import ADMIN_ROLES, Group, GroupMember, ProjectMember, User, utcnow
from .models.groups import MANUAL_MEMBERSHIP, MAX_GROUP_DESCRIPTION, MAX_GROUP_NAME, MAX_GROUP_NAME_KEY
from .principals import Viewer
from .projects import FieldProblem, Invalid, NotFound
from .roles import Forbidden
from .text_keys import fold, one_line_break

GROUPS_FORBIDDEN = N_("You can't change groups.")
DIRECTORY_FILLS = N_("The directory puts you in this group: it can't be left here.")
NOT_YOURS_TO_REMOVE = N_("Only an admin of the instance removes a group admin or a member the directory fills.")
MEMBERS_HIDDEN = N_("Only the admins of the instance see the members of a group.")
NAME_TAKEN = N_("A group with this name exists already.")
USER_UNKNOWN = N_("This user does not exist.")
ALREADY_IN_GROUP = N_("Already a member of the group.")
# The problems of a group's name (projects.name_problems), told apart from those of a project or workflow.
NAME_TEXTS = (N_("Enter a name.#of a group"), N_("The name can have at most {max} characters.#of a group"),
              N_("The name contains characters that are not allowed.#of a group"))


@dataclasses.dataclass(frozen=True)
class GroupRow:
    """A group as the admins of the instance see it."""

    id: int
    name: str
    description: str
    may_have_api_keys: bool
    member_count: int
    created_at: datetime
    updated_at: datetime


@dataclasses.dataclass(frozen=True)
class GroupName:
    """A group as anybody else sees it (R16): its id and name, nothing more."""

    id: int
    name: str


@dataclasses.dataclass(frozen=True)
class MemberRow:
    """A user in a group, as the admins and its group admins see them."""

    id: int
    name: str
    email: str
    group_admin: bool = False
    source: str = MANUAL_MEMBERSHIP


@dataclasses.dataclass(frozen=True)
class MyGroup:
    """A group on the page Groups (plan 28d): one's own, or every group for an instance admin."""

    id: int
    name: str
    description: str
    member_count: int
    i_manage: bool
    may_leave: bool = False  # in it by hand (one the directory fills stays the sync's)


def _is_admin(viewer: Viewer) -> bool:
    """An active admin of the instance (a service key is none)."""
    return isinstance(viewer, User) and viewer.instance_role in ADMIN_ROLES and not viewer.disabled


def _require_admin(viewer: Viewer, message: str = GROUPS_FORBIDDEN) -> None:
    if not _is_admin(viewer):
        raise Forbidden(message)


def _is_group_admin(db: Session, viewer: Viewer, group_id: int) -> bool:
    """A group admin of this group now (an active person; read at every change, so a flag or membership taken away
    ends it at once)."""
    return isinstance(viewer, User) and not viewer.disabled and bool(db.scalar(select(exists().where(
        GroupMember.group_id == group_id, GroupMember.user_id == viewer.id, GroupMember.is_admin.is_(True)))))


def may_manage_members(db: Session, viewer: Viewer, group_id: int) -> bool:
    """Whether `viewer` adds and removes people in the group: an instance admin, or one of its group admins."""
    return _is_admin(viewer) or _is_group_admin(db, viewer, group_id)


def _require_members(db: Session, viewer: Viewer, group_id: int, message: str = GROUPS_FORBIDDEN) -> None:
    if not may_manage_members(db, viewer, group_id):
        raise Forbidden(message)


def _by_name(entries: Iterable[Any]) -> builtins.list[Any]:
    """By the folded name (in Python: the names sort differently on the two databases)."""
    return sorted(entries, key=lambda entry: (fold(entry.name), entry.name, entry.id))


def _group(db: Session, group_id: int) -> Group:
    """The group, read afresh; NotFound for any other id."""
    group = None
    if projects.known_id(group_id):
        group = db.scalar(select(Group).where(Group.id == group_id).execution_options(populate_existing=True))
    if group is None:
        raise NotFound()
    return group


def _member_counts(db: Session, group_ids: builtins.list[int] | None = None) -> dict[int, int]:
    """{group id: how many users it has}; a group without any is missing."""
    query = select(GroupMember.group_id, func.count()).group_by(GroupMember.group_id)
    if group_ids is not None:
        query = query.where(GroupMember.group_id.in_(group_ids))
    return {group_id: number for group_id, number in db.execute(query)}


def _member_count(db: Session, group_id: int) -> int:
    return _member_counts(db, [group_id]).get(group_id, 0)


def _group_row(group: Group, member_count: int) -> GroupRow:
    return GroupRow(group.id, group.name, group.description, group.may_have_api_keys, member_count, group.created_at,
                    group.updated_at)


def _row(db: Session, group: Group) -> GroupRow:
    return _group_row(group, _member_count(db, group.id))


# --- reading --------------------------------------------------------------------------------------

def list(db: Session, viewer: Viewer) -> builtins.list[GroupRow] | builtins.list[GroupName]:  # noqa: A001 - the module's verb
    """Every group by the folded name: every detail for an admin, the names for anybody
    else (R16)."""
    found = db.scalars(select(Group)).all()
    if not _is_admin(viewer):
        return _by_name(GroupName(group.id, group.name) for group in found)
    counts = _member_counts(db)
    return _by_name(_group_row(group, counts.get(group.id, 0)) for group in found)


def get(db: Session, viewer: Viewer, group_id: int) -> GroupRow | GroupName:
    """One group, as list() shows it to the viewer; NotFound for an unknown id."""
    group = _group(db, group_id)
    return _row(db, group) if _is_admin(viewer) else GroupName(group.id, group.name)


def members(db: Session, actor: Viewer, group_id: int) -> builtins.list[MemberRow]:
    """The users of a group by the folded name, for an admin of the instance or a group admin of it."""
    group = _group(db, group_id)
    _require_members(db, actor, group.id, MEMBERS_HIDDEN)
    users = db.execute(select(User.id, User.name, User.email, GroupMember.is_admin, GroupMember.source)
                       .join(GroupMember, GroupMember.user_id == User.id).where(GroupMember.group_id == group.id))
    return _by_name(MemberRow(*user) for user in users)


def mine(db: Session, viewer: Viewer) -> builtins.list[MyGroup]:
    """The groups `viewer` is in (every group for an instance admin), with whether they manage its members."""
    if not isinstance(viewer, User):
        return []
    rows = db.execute(select(GroupMember.group_id, GroupMember.is_admin, GroupMember.source)
                      .where(GroupMember.user_id == viewer.id)).all()
    managed = {row.group_id: row.is_admin for row in rows}
    leavable = {row.group_id for row in rows if row.source == MANUAL_MEMBERSHIP}
    admin = _is_admin(viewer)
    found = db.scalars(select(Group) if admin else select(Group).where(Group.id.in_(builtins.list(managed)))).all()
    counts = _member_counts(db, [group.id for group in found])
    return _by_name(MyGroup(group.id, group.name, group.description, counts.get(group.id, 0),
                            admin or bool(managed.get(group.id)), group.id in leavable) for group in found)


# --- create, change, delete -----------------------------------------------------------------------

def _name_taken(db: Session, name_key: str, *, except_id: int | None) -> bool:
    found = select(Group.id).where(Group.name_key == name_key)
    if except_id is not None:
        found = found.where(Group.id != except_id)
    return db.scalar(found.limit(1)) is not None


def _problems(db: Session, *, name: str, description: str, group_id: int | None) -> builtins.list[FieldProblem]:
    problems = projects.name_problems(name, max_length=MAX_GROUP_NAME, max_key_length=MAX_GROUP_NAME_KEY,
                                      texts=NAME_TEXTS)
    if not problems and _name_taken(db, fold(name), except_id=group_id):
        problems.append(FieldProblem("name", NAME_TAKEN))
    return problems + projects.description_problems(description, max_length=MAX_GROUP_DESCRIPTION)


def create(db: Session, actor: User, *, name: str, description: str, may_have_api_keys: bool,
           ip: str | None = None) -> GroupRow:
    """A new group without members."""
    _require_admin(actor)
    name, description = name.strip(), one_line_break(description).strip()
    problems = _problems(db, name=name, description=description, group_id=None)
    if problems:
        raise Invalid(problems)
    now = utcnow()
    group = Group(name=name, name_key=fold(name), description=description, may_have_api_keys=may_have_api_keys,
                  created_at=now, updated_at=now)
    try:
        with savepoint(db):  # another request may have taken the name meanwhile: the unique key says so
            db.add(group)
            db.flush()
    except IntegrityError:
        raise Invalid([FieldProblem("name", NAME_TAKEN)]) from None
    audit.record(db, "group.created", actor=actor, target_type="group", target_id=group.id,
                 details={"name": name, "api_access": may_have_api_keys}, ip=ip)
    return _row(db, group)


def update(db: Session, actor: User, group_id: int, *, name: str | None = None, description: str | None = None,
           may_have_api_keys: bool | None = None, ip: str | None = None) -> GroupRow:
    """Change what is given (None keeps the value): the name, the description, whether the
    group's users may have API keys of their own (R8, read at every request of a key)."""
    _require_admin(actor)
    group = _group(db, group_id)
    name = group.name if name is None else name.strip()
    description = group.description if description is None else one_line_break(description).strip()
    allowed = group.may_have_api_keys if may_have_api_keys is None else may_have_api_keys
    problems = _problems(db, name=name, description=description, group_id=group.id)
    if problems:
        raise Invalid(problems)
    old_name = group.name
    changed = [field for field, old, new in (("name", group.name, name), ("description", group.description, description),
                                             ("api_access", group.may_have_api_keys, allowed)) if old != new]
    if not changed:
        return _row(db, group)
    try:
        # The changes go into the savepoint, so a taken name undoes them all.
        with projects.not_found_if_gone(db, (Group, group.id)):
            group.name, group.name_key, group.description, group.may_have_api_keys = \
                name, fold(name), description, allowed
            group.updated_at = utcnow()
            db.flush()
    except IntegrityError:
        raise Invalid([FieldProblem("name", NAME_TAKEN)]) from None
    details: dict[str, Any] = {"name": name, "changed": changed}
    if "name" in changed:
        details["from_name"] = old_name
    if "api_access" in changed:
        details["api_access"] = allowed
    audit.record(db, "group.updated", actor=actor, target_type="group", target_id=group.id, details=details, ip=ip)
    return _row(db, group)


def delete(db: Session, actor: User, group_id: int, *, ip: str | None = None) -> None:
    """Delete a group; its members and its memberships of projects go with it."""
    _require_admin(actor)
    group = _group(db, group_id)
    name, member_count = group.name, _member_count(db, group.id)
    project_count = db.scalar(select(func.count()).select_from(ProjectMember).where(ProjectMember.group_id == group.id))
    from .runs import approvals  # it reads the workflows

    approvals.forget(db, group_id=group.id)  # no new group with its number approves for it (SQLite; audit of 12. 12.)
    # A statement, not db.delete(): the database removes what refers to the group (ON DELETE), and a
    # group another request deleted meanwhile is no row here.
    if not db.execute(delete_rows(Group).where(Group.id == group.id)).rowcount:
        raise NotFound()
    audit.record(db, "group.deleted", actor=actor, target_type="group", target_id=group_id,
                 details={"name": name, "members": member_count, "projects": project_count}, ip=ip)


# --- members --------------------------------------------------------------------------------------

def _name_and_email(db: Session, user_id: int) -> tuple[str, str] | None:
    """The user's name and e-mail, read afresh; None when there is no such user."""
    if not projects.known_id(user_id):
        return None
    found = db.execute(select(User.name, User.email).where(User.id == user_id)).first()
    return None if found is None else (found.name, found.email)


def _in_group(db: Session, group_id: int, user_id: int) -> bool:
    return db.scalar(select(exists().where(GroupMember.group_id == group_id, GroupMember.user_id == user_id)))


def add_member(db: Session, actor: User, group_id: int, user_id: int, *, ip: str | None = None) -> MemberRow:
    """Put a user into the group: they get its roles in projects at once. An instance admin or a group admin."""
    group = _group(db, group_id)
    _require_members(db, actor, group.id)
    found = _name_and_email(db, user_id)
    if found is None:
        raise Invalid([FieldProblem("user_id", USER_UNKNOWN)])
    if _in_group(db, group.id, user_id):
        raise Invalid([FieldProblem("user_id", ALREADY_IN_GROUP)])
    try:
        with projects.not_found_if_gone(db, (Group, group.id)):
            db.add(GroupMember(group_id=group.id, user_id=user_id))
            db.flush()
    except IntegrityError:  # another request added them meanwhile, or deleted the user
        gone = db.scalar(select(User.id).where(User.id == user_id)) is None
        raise Invalid([FieldProblem("user_id", USER_UNKNOWN if gone else ALREADY_IN_GROUP)]) from None
    name, email = found
    audit.record(db, "group.member_added", actor=actor, target_type="group", target_id=group.id,
                 details={"user_id": user_id, "name": name}, ip=ip)
    return MemberRow(user_id, name, email)


def may_remove(actor: User, member_is_group_admin: bool, source: str) -> bool:
    """Whether `actor`, who manages the group's members, may take this member out: an instance admin anybody; a
    group admin neither another group admin (themselves included) nor a member the directory fills (plan 28d)."""
    return _is_admin(actor) or (not member_is_group_admin and source == MANUAL_MEMBERSHIP)


def remove_member(db: Session, actor: User, group_id: int, user_id: int, *, ip: str | None = None) -> None:
    """Take a user out of the group: its roles in projects are no longer theirs at once.
    NotFound when they are no member of it. A group admin removes neither another group admin (themselves
    included) nor a member the directory fills: those are an instance admin's (plan 28d)."""
    group = _group(db, group_id)
    _require_members(db, actor, group.id)
    found = _name_and_email(db, user_id)
    membership = db.get(GroupMember, (group.id, user_id)) if found is not None else None
    if membership is None:
        raise NotFound()
    if not may_remove(actor, membership.is_admin, membership.source):
        raise Forbidden(NOT_YOURS_TO_REMOVE)
    if not db.execute(delete_rows(GroupMember).where(GroupMember.group_id == group.id,
                                                     GroupMember.user_id == user_id)).rowcount:
        raise NotFound()
    audit.record(db, "group.member_removed", actor=actor, target_type="group", target_id=group.id,
                 details={"user_id": user_id, "name": found[0]}, ip=ip)


def set_admin(db: Session, actor: User, group_id: int, user_id: int, on: bool, *, ip: str | None = None) -> None:
    """Mark a member of the group as its group admin, or not (an instance admin only; plan 28d)."""
    _require_admin(actor)
    group = _group(db, group_id)
    membership = db.get(GroupMember, (group.id, user_id)) if projects.known_id(user_id) else None
    if membership is None:
        raise NotFound()
    if membership.is_admin != on:
        membership.is_admin = on
        db.flush()
        audit.record(db, "group.admin_set", actor=actor, target_type="group", target_id=group.id,
                     details={"user_id": user_id, "group_admin": on}, ip=ip)


def leave(db: Session, actor: User, group_id: int, *, ip: str | None = None) -> None:
    """Leave the group (the owner, 3. 12.): its roles in projects are no longer the actor's at once. NotFound when
    they are no member; a membership the directory fills stays (the next sync would bring it back)."""
    group = _group(db, group_id)
    membership = db.get(GroupMember, (group.id, actor.id))
    if membership is None:
        raise NotFound()
    if membership.source != MANUAL_MEMBERSHIP:
        raise Forbidden(DIRECTORY_FILLS)
    db.delete(membership)
    db.flush()
    audit.record(db, "group.member_left", actor=actor, target_type="group", target_id=group.id,
                 details={"user_id": actor.id}, ip=ip)
