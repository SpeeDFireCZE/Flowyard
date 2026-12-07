# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who else may use a workflow: people and groups granted it, each with a role on top of their role
in its project (design of roles and workflow permissions, W3; table workflow_members).

Whoever sees the workflow reads them; an owner of the workflow - by a grant, through its project
(an owner of the project owns its workflows), or an admin of the instance - adds, changes and
removes them: roles.Forbidden for a lower role, projects.NotFound for who does not see it (and for
a workflow in the trash). A grant only adds, so there is no last owner to keep: the project's
owners and the admins manage the workflow anyway. A workflow of a personal project may be granted
too; it is still its owner's. As in project_members (R16), a disabled account is there only for an
admin of the instance, marked; for anybody else it is not listed, and naming it gets what an
unknown id gets.

Every change records its audit event (workflow.member_added, workflow.member_role_changed,
workflow.member_removed) in the caller's transaction; a change to the same role records nothing.
A refused change is Invalid at "role", or at the key that named who is added ("user_id" or
"group_id"; "user_id" when none or both did), as an API client sends them."""
from __future__ import annotations

import builtins

from sqlalchemy import exists, or_, select
from sqlalchemy import delete as delete_rows
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, projects, roles, workflows
from .i18n_keys import N_
from .models import Group, User, Workflow, WorkflowMember
from .principals import Viewer
from .project_members import (CHOOSE_MEMBER, MEMBER_UNKNOWN, ROLE_UNKNOWN, Member, list_position, member_details,
                              member_entry, principal_name, who_field)
from .projects import FieldProblem, Invalid, NotFound

ALREADY_GRANTED = N_("Already has this workflow.")


def _with_names():
    return (select(WorkflowMember, User.name, Group.name, User.disabled)
            .outerjoin(User, User.id == WorkflowMember.user_id).outerjoin(Group, Group.id == WorkflowMember.group_id))


def _as_member(db: Session, viewer: Viewer, row: WorkflowMember) -> Member:
    return member_entry(*db.execute(_with_names().where(WorkflowMember.id == row.id)).one(), full=projects.is_admin(viewer))


def list(db: Session, viewer: Viewer, workflow_id: int) -> builtins.list[Member]:  # noqa: A001 - the module's verb
    """Those granted a workflow the viewer sees, people by name, then groups by name; the disabled
    accounts only for an admin of the instance (R16)."""
    workflow = workflows.get_visible(db, viewer, workflow_id)
    full = projects.is_admin(viewer)
    query = _with_names().where(WorkflowMember.workflow_id == workflow.id)
    if not full:
        query = query.where(or_(WorkflowMember.user_id.is_(None), User.disabled.is_(False)))
    return sorted((member_entry(*row, full=full) for row in db.execute(query)), key=list_position)


def _managed(db: Session, actor: User, workflow_id: int) -> Workflow:
    """The workflow whose grants the actor, an owner of it, is about to change."""
    workflow = workflows.get_visible(db, actor, workflow_id)
    roles.require_workflow(db, actor, workflow, "owner")
    return workflow


def _row(db: Session, actor: User, workflow_id: int, member_id: int) -> WorkflowMember:
    """The grant of this workflow, read afresh; NotFound for any other id, and for that of a disabled
    account when the actor is no admin of the instance (R16)."""
    row = None
    if projects.known_id(member_id):
        query = select(WorkflowMember).where(WorkflowMember.id == member_id, WorkflowMember.workflow_id == workflow_id)
        if not projects.is_admin(actor):
            query = query.where(~exists().where(User.id == WorkflowMember.user_id, User.disabled.is_(True)))
        row = db.scalar(query.execution_options(populate_existing=True))
    if row is None:
        raise NotFound()
    return row


def _granted(db: Session, workflow_id: int, *, user_id: int | None, group_id: int | None) -> bool:
    who = WorkflowMember.user_id == user_id if user_id is not None else WorkflowMember.group_id == group_id
    return db.scalar(select(exists().where(WorkflowMember.workflow_id == workflow_id, who)))


def _addition_problems(db: Session, actor: User, workflow_id: int, *, user_id: int | None, group_id: int | None,
                       role: str) -> builtins.list[FieldProblem]:
    problems = []
    if (user_id is None) == (group_id is None):
        problems.append(FieldProblem("user_id", CHOOSE_MEMBER))
    elif principal_name(db, actor, user_id=user_id, group_id=group_id) is None:
        problems.append(FieldProblem(who_field(group_id=group_id), MEMBER_UNKNOWN))
    elif _granted(db, workflow_id, user_id=user_id, group_id=group_id):
        problems.append(FieldProblem(who_field(group_id=group_id), ALREADY_GRANTED))
    if role not in roles.ROLES:
        problems.append(FieldProblem("role", ROLE_UNKNOWN))
    return problems


def add(db: Session, actor: User, workflow_id: int, *, user_id: int | None = None, group_id: int | None = None,
        role: str, ip: str | None = None) -> Member:
    """Grant the workflow to a user or a group (exactly one) in `role`."""
    workflow = _managed(db, actor, workflow_id)
    problems = _addition_problems(db, actor, workflow.id, user_id=user_id, group_id=group_id, role=role)
    if problems:
        raise Invalid(problems)
    row = WorkflowMember(workflow_id=workflow.id, user_id=user_id, group_id=group_id, role=role, added_by=actor.id)
    try:
        with projects.not_found_if_gone(db, (Workflow, workflow.id)):
            db.add(row)
            db.flush()
    except IntegrityError:  # another request granted it meanwhile, or deleted the user or group
        gone = principal_name(db, actor, user_id=user_id, group_id=group_id) is None
        raise Invalid([FieldProblem(who_field(group_id=group_id), MEMBER_UNKNOWN if gone else ALREADY_GRANTED)]) \
            from None
    member = _as_member(db, actor, row)
    audit.record(db, "workflow.member_added", actor=actor, target_type="workflow", target_id=workflow.id,
                 details=member_details(member, role=role), ip=ip)
    return member


def change_role(db: Session, actor: User, workflow_id: int, member_id: int, role: str, *,
                ip: str | None = None) -> Member:
    """Give a grant another role."""
    workflow = _managed(db, actor, workflow_id)
    row = _row(db, actor, workflow.id, member_id)
    if role not in roles.ROLES:
        raise Invalid([FieldProblem("role", ROLE_UNKNOWN)])
    old = row.role
    if old == role:
        return _as_member(db, actor, row)
    with projects.not_found_if_gone(db, (WorkflowMember, row.id)):
        row.role = role
        db.flush()
    member = _as_member(db, actor, row)
    audit.record(db, "workflow.member_role_changed", actor=actor, target_type="workflow", target_id=workflow.id,
                 details=member_details(member, **{"from": old, "to": role}), ip=ip)
    return member


def remove(db: Session, actor: User, workflow_id: int, member_id: int, *, ip: str | None = None) -> None:
    """Take a grant away; it holds no more from the next request."""
    workflow = _managed(db, actor, workflow_id)
    member = _as_member(db, actor, _row(db, actor, workflow.id, member_id))
    if not db.execute(delete_rows(WorkflowMember).where(WorkflowMember.id == member.id)).rowcount:
        raise NotFound()
    audit.record(db, "workflow.member_removed", actor=actor, target_type="workflow", target_id=workflow.id,
                 details=member_details(member, role=member.role), ip=ip)
