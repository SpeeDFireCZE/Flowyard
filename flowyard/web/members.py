# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the dialog Members of a project's page shows (design of users and API keys, R4, R6, R16,
section 5; templates/_project_members.html). The routes that change the members are those of
the project's page (web/projects.py); the rules are flowyard.project_members'.

Every member reads the list: people first, then groups, each with the role; a disabled account
only an admin of the instance, marked (R16: for anybody else it does not exist, so the
note on the last owner tells them nothing they do not see). An owner of a team project also gets
a choice of the role for each member, Remove for each (a dialog that asks first; neither for the
project's last active owner, R6, which shows its role with a note) and Add: a choice of a person
or a group who is no member yet, and of the role (viewer by default, the least). Who chooses sees
names only, unless they are an admin of the instance, who also see each person's
address (R16). A personal project lists its owner, the only one it has (no member row:
project_members.list answers nothing for it), and takes nobody else."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import groups, i18n, project_members, projects, roles, users_admin, workflow_members
from ..i18n_keys import N_
from ..models import Project, ProjectMember, User, Workflow, WorkflowMember

ROLE_NAMES = {"viewer": N_("Viewer#role in a project"), "runner": N_("Runner#role in a project"),
              "editor": N_("Editor#role in a project"), "owner": N_("Owner#role in a project")}
KIND_NAMES = {"user": N_("Person#a member of a project"), "group": N_("Group#a member of a project")}
YOU = N_("(you)")
# What New member sends for a choice: "user-<id>" or "group-<id>".
CHOICE = re.compile(r"(user|group)-([0-9]{1,10})")
# Chosen by default for a new member: the least role.
NEW_ROLE = "viewer"


def chosen_member(value: str) -> dict[str, int]:
    """The keyword (user_id or group_id) of project_members.add for the choice of New member:
    nothing for no choice (the domain asks for one), and for anything that names no user or group
    the user 0, whom the domain calls unknown, so a forged value gets the same answer as a
    vanished one."""
    if not value:
        return {}
    found = CHOICE.fullmatch(value)
    if found is None:
        return {"user_id": 0}
    return {f"{found.group(1)}_id": int(found.group(2))}


def role_options() -> list[tuple[str, str]]:
    """(role, its name) of each role, from the least to the highest."""
    return [(role, i18n.translate(ROLE_NAMES[role])) for role in roles.ROLES]


def _entry(member_id: int | None, kind: str, name: str, role: str, *, you: bool,
           last_owner: bool = False, disabled: bool = False) -> dict[str, Any]:
    """One row of the list; `you`: the reader's own (the kind says so); `last_owner`: the project's
    only active owner, whose role stays (R6); `disabled`: a disabled account, which only an admin
    of the instance reads (R16)."""
    known = ROLE_NAMES.get(role)
    kind_name = i18n.translate(KIND_NAMES[kind]) + (" " + i18n.translate(YOU) if you else "")
    return {"id": member_id, "kind": kind, "kind_name": kind_name, "name": name, "role": role,
            "role_name": i18n.translate(known) if known else role, "last_owner": last_owner, "disabled": disabled}


def last_owner(db: Session, project_id: int) -> int | None:
    """The member row of a team project's only active owner (R6), whose row offers neither another
    role nor Remove, as Settings → Users hides what R2 forbids; None when it has more than one."""
    owners = project_members.active_owners(db, project_id)
    return next(iter(owners)) if len(owners) == 1 else None


def _choices(db: Session, viewer: User, taken: set[tuple[str, int]]) -> tuple[list, list]:
    """(people, groups) who are no members yet, as (value, text) of New member. A disabled account
    is offered to nobody (for an admin of the instance the directory still holds it)."""
    full = projects.is_admin(viewer)
    people = [(f"user-{person.id}", f"{person.name} ({person.email})"
               if full and isinstance(person, users_admin.UserRow) else person.name)
              for person in users_admin.directory(db, viewer)
              if ("user", person.id) not in taken and not getattr(person, "disabled", False)]
    teams = [(f"group-{group.id}", group.name) for group in groups.list(db, viewer) if ("group", group.id) not in taken]
    return people, teams


def members_context(db: Session, viewer: User, project: Project, role: str | None, *,
                    typed: Mapping[str, str] | None = None, choices_address: str | None = None) -> dict[str, Any]:
    """The dialog Members of `project` for a viewer with `role` there; `typed`: what New member
    sent, after a refusal ({"member", "role"}). The choice of every account and group of New member
    is drawn only after a refusal or when `choices_address` is None (the page asked for it,
    ?members=1); else the dialog links to that address (left in TODO.md: a large directory)."""
    personal = project.kind != "team"
    manage = not personal and role == "owner"
    if personal:
        entries = _project_entries(db, viewer, project)
    else:
        found = project_members.list(db, viewer, project.id)
        kept = last_owner(db, project.id) if manage else None
        entries = [_entry(member.id, member.kind, member.name, member.role,
                          you=member.kind == "user" and member.principal_id == viewer.id,
                          last_owner=member.id == kept, disabled=bool(member.disabled)) for member in found]
    # An owner of the project directly or through a group manages it as its owner (as Mine counts).
    owns = not personal and "owner" in db.scalars(select(ProjectMember.role).where(
        ProjectMember.project_id == project.id, roles.memberships_of(viewer.id))).all()
    context = {"entries": entries, "count": len(entries), "manage": manage, "personal": personal,
               "orphaned": personal and project.owner is None, "roles": role_options(),
               # P2: a team project whose last owner left; P3: an admin of the instance who
               # is no owner of the project manages it as such, without being one of its members.
               "ownerless": manage and not project_members.active_owners(db, project.id),
               "managed_as": viewer.instance_role if manage and projects.is_admin(viewer) and not owns else None}
    if manage:
        _add_choices(context, db, viewer, found, typed, choices_address)
    return context


def _add_choices(context: dict[str, Any], db: Session, viewer: User, found: list[Any],
                 typed: Mapping[str, str] | None, choices_address: str | None) -> None:
    """For who manages: the choice of who is not among `found` yet, after a refusal or when `choices_address` is
    None; else the link to that address."""
    if typed is None and choices_address is not None:
        context["choices_address"] = choices_address
        return
    typed = typed or {}
    people, teams = _choices(db, viewer, {(member.kind, member.principal_id) for member in found})
    context.update(people=people, groups=teams,
                   new={"member": typed.get("member", ""), "role": typed.get("role", NEW_ROLE)})


def _project_entries(db: Session, viewer: User, project: Project) -> list[dict[str, Any]]:
    """The members of a project as the dialogs list them (read only)."""
    if project.kind != "team":
        owner = project.owner
        return [_entry(None, "user", owner.name, "owner", you=owner.id == viewer.id)] if owner is not None else []
    return [_entry(member.id, member.kind, member.name, member.role,
                   you=member.kind == "user" and member.principal_id == viewer.id, disabled=bool(member.disabled))
            for member in project_members.list(db, viewer, project.id)]


def _owns_without_admin(db: Session, viewer: User, workflow: Workflow) -> bool:
    """Whether the viewer owns the workflow by a role of their own, not as an admin of the instance:
    their personal project, an owner of the team project, or a grant (directly or by a group)."""
    project = workflow.project
    if project.kind != "team":
        return project.owner_user_id == viewer.id
    in_project = db.scalars(select(ProjectMember.role).where(ProjectMember.project_id == project.id,
                                                             roles.memberships_of(viewer.id))).all()
    granted = db.scalars(select(WorkflowMember.role).where(WorkflowMember.workflow_id == workflow.id,
                                                           roles.memberships_of(viewer.id, WorkflowMember))).all()
    return "owner" in [*in_project, *granted]


def workflow_members_context(db: Session, viewer: User, workflow: Workflow, *,
                             typed: Mapping[str, str] | None = None,
                             choices_address: str | None = None) -> dict[str, Any]:
    """The dialog Permissions of a workflow's page (templates/_workflow_members.html; design of
    roles and workflow permissions, W4): its project's members, read only - None for somebody
    granted the workflow alone, who does not see the project - with a link to the project's
    Permissions for an owner of a team project; and those granted this workflow, whom an owner
    of the workflow changes (with Add: people and groups not granted it yet)."""
    project = workflow.project
    in_project = roles.effective_role(db, viewer, project)
    manage = roles.at_least(roles.workflow_role(db, viewer, workflow), "owner")
    found = workflow_members.list(db, viewer, workflow.id)
    context = {
        "from_project": _project_entries(db, viewer, project) if in_project is not None else None,
        "project_link": f"/projects/{project.id}#members" if project.kind == "team" and in_project == "owner" else None,
        "entries": [_entry(member.id, member.kind, member.name, member.role,
                           you=member.kind == "user" and member.principal_id == viewer.id,
                           disabled=bool(member.disabled)) for member in found],
        "manage": manage, "roles": role_options(),
        # W1: an admin of the instance who owns nothing of it manages it as an admin, and is told so.
        "managed_as_admin": manage and projects.is_admin(viewer) and not _owns_without_admin(db, viewer, workflow)}
    if manage:
        _add_choices(context, db, viewer, found, typed, choices_address)
    return context
