# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who else may use a workflow: people and groups granted it, each with a role on top of their role
in its project (design of roles and workflow permissions, W3; table workflow_members; the rules it
shares with the members of a project are in flowyard.membership).

Whoever sees the workflow reads them; an owner of the workflow - by a grant, through its project
(an owner of the project owns its workflows), or an admin of the instance - adds, changes and
removes them: roles.Forbidden for a lower role, projects.NotFound for who does not see it (and for
a workflow in the trash). A grant only adds, so there is no last owner to keep: the project's
owners and the admins manage the workflow anyway. A workflow of a personal project may be granted
too; it is still its owner's."""
from __future__ import annotations

import builtins

from sqlalchemy.orm import Session

from . import membership, workflows
from .i18n_keys import N_
from .membership import Member
from .models import User, Workflow, WorkflowMember
from .principals import Viewer

ROWS = membership.Rows("workflow", Workflow, WorkflowMember, already=N_("Already has this workflow."))


def list(db: Session, viewer: Viewer, workflow_id: int) -> builtins.list[Member]:  # noqa: A001 - the module's verb
    """Those granted a workflow the viewer sees, people by name, then groups by name."""
    return ROWS.list(db, viewer, workflows.get_visible(db, viewer, workflow_id).id)


def _managed(db: Session, actor: User, workflow_id: int) -> int:
    """The id of the workflow whose grants the actor, an owner of it, is about to change."""
    return workflows.get_as(db, actor, workflow_id, "owner").id


def add(db: Session, actor: User, workflow_id: int, *, user_id: int | None = None, group_id: int | None = None,
        role: str, ip: str | None = None) -> Member:
    """Grant the workflow to a user or a group (exactly one) in `role`."""
    return ROWS.add(db, actor, _managed(db, actor, workflow_id), user_id=user_id, group_id=group_id, role=role, ip=ip,
                    added_by=actor.id)


def change_role(db: Session, actor: User, workflow_id: int, member_id: int, role: str, *,
                ip: str | None = None) -> Member:
    """Give a grant another role."""
    workflow_id = _managed(db, actor, workflow_id)
    row = ROWS.get(db, actor, workflow_id, member_id)
    membership.known_role(role)
    return ROWS.change_role(db, actor, workflow_id, row, role, ip=ip)


def remove(db: Session, actor: User, workflow_id: int, member_id: int, *, ip: str | None = None) -> None:
    """Take a grant away; it holds no more from the next request."""
    workflow_id = _managed(db, actor, workflow_id)
    ROWS.remove(db, actor, workflow_id, ROWS.get(db, actor, workflow_id, member_id), ip=ip)
