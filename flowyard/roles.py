# SPDX-License-Identifier: AGPL-3.0-or-later
"""Roles in projects and workflows: what somebody may do in a project or with a workflow they see
(design of users and API keys, R4, R5 and R12; design of roles and workflow permissions, W2, W3).

Each role includes the ones before it:
- viewer sees the project, its workflows and their runs;
- runner also runs them;
- editor also creates workflows in the project, and changes and copies them;
- owner also manages the members and changes and deletes the project, and moves and deletes its
  workflows (W2: the settings of a project or a workflow are an owner's).
A workflow also takes users and groups of its own (WorkflowMember): the role on a workflow is the
highest of the role in its project and those grants (W3), which only ever add. Somebody granted a
workflow alone sees that workflow and nothing else of the project (projects.shared_condition).

The role of a user is the highest of their direct membership and the memberships of their groups,
read at every call, so leaving a group takes its role away at once. An admin of the
instance is an owner of every project; a personal project is its owner's alone (no member rows
count there). A service key reads team projects as a viewer when one of its scopes reads them, and
never sees a personal project (R12); keys change nothing (R11).

No role: the project does not exist for the viewer (projects.NotFound, 404). A role too low:
Forbidden (403), the project stays visible. flowyard.projects lists by memberships_of(), which
counts the same rows, so what a list shows always has a role.

Forbidden is the refusal of user and group management too (flowyard.users_admin,
flowyard.groups), each with its own sentence: the 403 page and the API say the refusal's
message."""
# Adapted from Flowyard's prototype (same author): the ranks of the roles and the highest of the direct and the group
# grants, here per project.
from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.orm import Session

from . import projects
from .i18n_keys import N_
from .models import ALL_SCOPES, GroupMember, Project, ProjectMember, User, Workflow, WorkflowMember
from .principals import ServiceKeyViewer, Viewer

ROLES = ("viewer", "runner", "editor", "owner")
_RANK = {role: rank for rank, role in enumerate(ROLES)}
# A service key with one of these scopes reads the team projects (as a viewer): their workflows, the
# runs of those, their numbers (GET /api/v1/insights, the one route of insights:read); each route
# still asks for its own scope.
PROJECT_READING_SCOPES = frozenset({ALL_SCOPES, "workflows:read", "executions:read", "projects:read", "insights:read"})


# The sentence of a refusal in a project (R5); user and group management have their own.
ROLE_TOO_LOW = N_("You don't have permission for this in the project. Ask the project's owner.")
# The same for somebody granted a workflow alone, who sees neither its project nor its owners (W3).
WORKFLOW_ROLE_TOO_LOW = N_("You don't have permission for this on the workflow. Ask its owner.")
COPY_NEEDS_THE_PROJECT = N_("A copy is a new workflow of its project: an editor of the project makes it.")


class Forbidden(PermissionError):
    """The viewer sees the object, but may not do this with it. `message` is the translation key of
    the sentence that says why and whom to ask; by default the role in the project is too low."""

    def __init__(self, message: str = ROLE_TOO_LOW) -> None:
        super().__init__(message)
        self.message = message


def is_active_admin(viewer: object) -> bool:
    """An admin of the instance whose account is on (a service key is none)."""
    return projects.is_admin(viewer) and not viewer.disabled


def require_admin(viewer: object, refusal: str) -> None:
    """Forbidden, with the sentence `refusal`, for anybody but an active admin of the instance."""
    if not is_active_admin(viewer):
        raise Forbidden(refusal)


def _check_known(minimum: str) -> None:
    if minimum not in _RANK:
        raise ValueError(f"unknown role {minimum!r}")


def at_least(role: str | None, minimum: str) -> bool:
    """Whether `role` (None: no role; a role no code gives counts as none) includes `minimum`."""
    _check_known(minimum)
    return role in _RANK and _RANK[role] >= _RANK[minimum]


def highest(found: Iterable[str | None]) -> str | None:
    """The highest of the roles, None for none (roles no code gives are left out)."""
    return max((role for role in found if role in _RANK), key=_RANK.__getitem__, default=None)


def memberships_of(user_id: int, table: type[ProjectMember] | type[WorkflowMember] = ProjectMember
                   ) -> ColumnElement[bool]:
    """The member rows that give the user a role, as a condition on ProjectMember (or, with
    `table`, WorkflowMember): their own and those of their groups, with one of ROLES."""
    groups = select(GroupMember.group_id).where(GroupMember.user_id == user_id)
    return and_(table.role.in_(ROLES), or_(table.user_id == user_id, table.group_id.in_(groups)))


def reads_projects(key: ServiceKeyViewer) -> bool:
    return not key.scopes.isdisjoint(PROJECT_READING_SCOPES)


def effective_role(db: Session, viewer: Viewer, project: Project) -> str | None:
    """The viewer's role in the project; None when they have none (and so do not see it)."""
    if isinstance(viewer, ServiceKeyViewer):
        return "viewer" if project.kind == "team" and reads_projects(viewer) else None
    return "owner" if projects.is_admin(viewer) else own_role(db, viewer, project)


def own_role(db: Session, user: User, project: Project) -> str | None:
    """The user's role in the project by membership alone (an admin's override of projects left out): what counts for
    using a credential, and what a deleted author leaves beside its versions (plan 82)."""
    return own_roles(db, user, [project])[project.id]


def own_roles(db: Session, user: User, found: Iterable[Project]) -> dict[int, str | None]:
    """{project id: own_role()} of each project, with one query for all the team projects."""
    found = list(found)
    held: dict[int, str | None] = {project.id: "owner" if project.owner_user_id == user.id else None
                                   for project in found if project.kind != "team"}
    given: dict[int, list[str]] = {project.id: [] for project in found if project.kind == "team"}
    if given:
        for project_id, role in db.execute(select(ProjectMember.project_id, ProjectMember.role).where(
                ProjectMember.project_id.in_(given), memberships_of(user.id))):
            given[project_id].append(role)
    return held | {project_id: highest(those) for project_id, those in given.items()}


def own_workflow_role(db: Session, user: User, workflow: Workflow) -> str | None:
    """The user's role on a workflow by membership in its project and grants alone (as own_role)."""
    return highest([own_role(db, user, workflow.project), *_granted(db, user, [workflow.id]).get(workflow.id, ())])


def standing_role(db: Session, user: User, workflow: Workflow) -> str | None:
    """The user's role on a workflow for what a version does for them (plan 82): workflow_role; for an account turned
    off only what its own memberships and grants give, without an admin's reach over every project (the review: turned
    off, an admin's versions kept it, while a deleted admin's kept nothing)."""
    return (own_workflow_role if user.disabled else workflow_role)(db, user, workflow)


def effective_roles(db: Session, viewer: Viewer, found: Iterable[Project]) -> dict[int, str | None]:
    """{project id: effective_role()} of each project, with one query for all the team projects of
    a member (the lists of the pages ask for the projects of their rows)."""
    if isinstance(viewer, ServiceKeyViewer) or projects.is_admin(viewer):
        return {project.id: effective_role(db, viewer, project) for project in found}
    return own_roles(db, viewer, found)


def _granted(db: Session, viewer: Viewer, workflow_ids: list[int]) -> dict[int, list[str]]:
    """{workflow id: the roles granted to the viewer on it} (W3; none for a service key)."""
    if isinstance(viewer, ServiceKeyViewer) or not workflow_ids:
        return {}
    found: dict[int, list[str]] = {}
    for workflow_id, role in db.execute(select(WorkflowMember.workflow_id, WorkflowMember.role).where(
            WorkflowMember.workflow_id.in_(workflow_ids), memberships_of(viewer.id, WorkflowMember))):
        found.setdefault(workflow_id, []).append(role)
    return found


def workflow_role(db: Session, viewer: Viewer, workflow: Workflow) -> str | None:
    """The viewer's role on the workflow: the highest of their role in its project and the grants
    of the workflow to them and their groups (W3); None when they have none."""
    return workflow_roles(db, viewer, [workflow])[workflow.id]


def workflow_roles(db: Session, viewer: Viewer, found: Iterable[Workflow]) -> dict[int, str | None]:
    """{workflow id: workflow_role()} of each workflow, with one query for the projects and one for
    the grants."""
    found = list(found)
    held = effective_roles(db, viewer, {workflow.project_id: workflow.project for workflow in found}.values())
    granted = _granted(db, viewer, [workflow.id for workflow in found])
    # highest() leaves out None: no role in the project adds nothing, nor does one of a project it was just moved from
    return {workflow.id: highest([held.get(workflow.project_id), *granted.get(workflow.id, ())]) for workflow in found}


def owns_a_workflow_in(db: Session, viewer: Viewer, project_id: int) -> bool:
    """Whether a grant makes the viewer an owner of a live workflow of the project (W3): its page
    then needs Move and Delete for that row, also once its list is drawn again in place."""
    if isinstance(viewer, ServiceKeyViewer):
        return False
    return db.scalar(select(WorkflowMember.id).join(Workflow, Workflow.id == WorkflowMember.workflow_id).where(
        Workflow.project_id == project_id, Workflow.deleted_at.is_(None), WorkflowMember.role == "owner",
        memberships_of(viewer.id, WorkflowMember)).limit(1)) is not None


def require_workflow(db: Session, viewer: Viewer, workflow: Workflow, minimum: str) -> str:
    """The viewer's role on the workflow, if it includes `minimum`. No role: projects.NotFound; a
    lower one: Forbidden."""
    _check_known(minimum)
    role = workflow_role(db, viewer, workflow)
    if role is None:
        raise projects.NotFound()
    if not at_least(role, minimum):
        raise Forbidden(ROLE_TOO_LOW if effective_role(db, viewer, workflow.project) else WORKFLOW_ROLE_TOO_LOW)
    return role


def require(db: Session, viewer: Viewer, project: Project, minimum: str) -> str:
    """The viewer's role in the project, if it includes `minimum`. No role: projects.NotFound; a
    lower one: Forbidden."""
    _check_known(minimum)
    role = effective_role(db, viewer, project)
    if role is None:
        raise projects.NotFound()
    if not at_least(role, minimum):
        raise Forbidden()
    return role
