# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whom a saved version acts for (plan 82; the owner, 13. 12. 2026).

A run of a saved version acts for whoever saved it: its credentials, its project's variables and the workflows it
calls are those that person may use. When the account was turned off or deleted, the run acted for nobody and its
steps failed, and nobody was told before. Now:

- an author turned off still counts, with the rights the account's memberships and shares give;
- an author deleted leaves on each version the role the account had in the workflow's project by its own membership
  (a WorkflowVersionStanding, written by users_admin.delete): the run acts for the project in that role, a Standing;
  nothing outside the project is open to it;
- a version with neither (deleted before plan 82, moved to another project since, or saved by somebody with no role
  in the project) acts for nobody, as before.

A workflow whose UAT or production version's author is gone says so (gone): saving it again makes the saver its
author. The engine knows none of this: the queue and the pages ask here."""
from __future__ import annotations

import dataclasses
from collections.abc import Iterable
from typing import Any

from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.orm import Session

from . import roles
from .i18n_keys import N_
from .models import Project, User, Workflow, WorkflowVersion, WorkflowVersionStanding


SAVE_AGAIN = N_("Save it again")


@dataclasses.dataclass(frozen=True)
class Standing:
    """The project a deleted author's version acts for, in the role the author had there (None: none)."""

    project_id: int
    role: str | None


def of_version(db: Session, workflow: Workflow, version: WorkflowVersion | None) -> User | Standing | None:
    """Whom a run of the version acts for: the account that saved it (turned off or not), the project in the role
    kept for a deleted one, or nobody."""
    if version is None:
        return None
    if version.saved_by is not None:
        return db.get(User, version.saved_by)
    kept = db.get(WorkflowVersionStanding, version.id)
    return Standing(workflow.project_id, kept.role) if kept is not None else None


def of_number(db: Session, workflow: Workflow | None, number: int | None) -> User | Standing | None:
    """of_version() by the version's number in the workflow; nobody for a workflow gone meanwhile."""
    if workflow is None:
        return None
    return of_version(db, workflow, db.scalar(select(WorkflowVersion).where(
        WorkflowVersion.workflow_id == workflow.id, WorkflowVersion.number == number)))


def of_kept(db: Session, workflow_id: int, number: int | None, user_id: int | None) -> User | Standing | None:
    """For what keeps a version by its number beside who it is for (a webhook's path, a form, a chat's or a mailbox's
    watcher): the version's author as of_number says; with no version (somebody's test listener, a look by hand)
    the account `user_id`, never one turned off."""
    if number is not None:
        workflow = db.get(Workflow, workflow_id)
        return of_number(db, workflow, number) if workflow is not None else None
    person = db.get(User, user_id) if user_id is not None else None
    return person if person is not None and not person.disabled else None


def keep_roles(db: Session, user: User) -> None:
    """Before the account is deleted: beside each version it saved, the role it has in the workflow's project by its
    own membership; none where it has none (given only the workflow: its versions used nothing of the project, and
    use nothing now)."""
    held: dict[int, str | None] = {}
    saved = select(WorkflowVersion.id).where(WorkflowVersion.saved_by == user.id)
    # a version with an author has none kept; one statement makes sure (the review: a query for each version)
    db.execute(delete(WorkflowVersionStanding).where(WorkflowVersionStanding.version_id.in_(saved)))
    rows = db.execute(select(WorkflowVersion.id, Workflow.project_id).join(
        Workflow, Workflow.id == WorkflowVersion.workflow_id).where(WorkflowVersion.saved_by == user.id)).all()
    for version_id, project_id in rows:
        if project_id not in held:
            project = db.get(Project, project_id)
            held[project_id] = roles.own_role(db, user, project) if project is not None else None
        if held[project_id] is not None:
            db.add(WorkflowVersionStanding(version_id=version_id, role=held[project_id]))


def forget_roles(db: Session, workflow_id: int) -> None:
    """The workflow moved to another project: the roles kept were for the old one."""
    versions = select(WorkflowVersion.id).where(WorkflowVersion.workflow_id == workflow_id)
    db.execute(delete(WorkflowVersionStanding).where(WorkflowVersionStanding.version_id.in_(versions)))


def _gone_condition() -> Any:
    """gone() as a condition on WorkflowVersion: no author, or one turned off."""
    return or_(WorkflowVersion.saved_by.is_(None),
               exists().where(User.id == WorkflowVersion.saved_by, User.disabled.is_(True)))


def needing(db: Session, found: Iterable[Workflow]) -> dict[int, list[str]]:
    """{workflow id: the environments ("uat", "production") whose version's author is gone}: those workflows ask to
    be saved again; one query for a list."""
    held: dict[int, list[tuple[int, str]]] = {}
    for workflow in found:
        for environment, version_id in (("uat", workflow.uat_version_id),
                                        ("production", workflow.production_version_id)):
            if version_id is not None:
                held.setdefault(version_id, []).append((workflow.id, environment))
    if not held:
        return {}
    without = set(db.scalars(select(WorkflowVersion.id).where(WorkflowVersion.id.in_(held), _gone_condition())))
    asking: dict[int, list[str]] = {}
    for workflow in found:  # in the order uat, production; the versions are the rows the list already read
        for environment, version in (("uat", workflow.uat_version), ("production", workflow.production_version)):
            if version is not None and (version.id in without or unchosen_action(version.definition)):
                asking.setdefault(workflow.id, []).append(environment)
    return asking


def needing_of(db: Session, workflow: Workflow) -> list[str]:
    """needing() of one workflow: the environments whose version's author is gone (its page and the editor)."""
    return needing(db, [workflow]).get(workflow.id, [])


def running_of(db: Session, user_id: int) -> int:
    """How many workflows run, in UAT or production, a version the account saved (the Users page says so before the
    account is turned off or deleted)."""
    return db.scalar(select(func.count(func.distinct(Workflow.id))).join(
        WorkflowVersion, or_(WorkflowVersion.id == Workflow.uat_version_id,
                             WorkflowVersion.id == Workflow.production_version_id)).where(
        WorkflowVersion.saved_by == user_id, Workflow.deleted_at.is_(None))) or 0


def unchosen_action(definition: Any) -> bool:
    """Whether an action on failure that runs a workflow has nobody who chose it (the account deleted since:
    failure_actions.forget): it starts nothing until somebody chooses it again."""
    for step in (definition or {}).get("nodes", []) if isinstance(definition, dict) else []:
        action = step.get("settings", {}).get("on_failure") if isinstance(step.get("settings"), dict) else None
        if isinstance(action, dict) and action.get("run") == "workflow" and not isinstance(action.get("set_by"), int):
            return True
    return False


def gone(db: Session, version: WorkflowVersion | None) -> bool:
    """Whether the version's author is turned off or deleted, or an action on failure of it has nobody who chose it:
    its workflow asks to be saved again, and the save makes the saver both."""
    if version is None:
        return False
    saver: Any = db.get(User, version.saved_by) if version.saved_by is not None else None
    return saver is None or bool(saver.disabled) or unchosen_action(version.definition)
