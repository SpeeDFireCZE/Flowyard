# SPDX-License-Identifier: AGPL-3.0-or-later
"""The projects and workflows an API key is limited to (design of the key selection, K1-K6).

- selectable(): what a key may be limited to, which is what it may read at all: for a service key
  the team projects and their workflows (R12), for a personal key the projects and workflows of the
  user's lists (an admin's: their own personal project and the team projects).
- checked(): the chosen ids, each once; one that is not selectable is a problem at its field
  ("projects" or "workflows"), so a forged form chooses nothing it may not see.
- store(): the rows of api_key_projects and api_key_workflows and the key's `limited`: chosen
  nothing means not limited. A key limited once stays limited when its choices are deleted, and
  then reads nothing (K6).
- limit_of(): the KeyLimit a request with the key reads within (projects.visible_condition and
  projects.workflow_condition apply it); None for a key not limited.
"""
from __future__ import annotations

import dataclasses
from collections.abc import Iterable

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import projects
from .i18n_keys import N_
from .models import ApiKey, ApiKeyProject, ApiKeyWorkflow, Project, User, Workflow
from .principals import KeyLimit
from .projects import FieldProblem

PROJECT_NOT_OFFERED = N_("Choose only from the projects offered.")
WORKFLOW_NOT_OFFERED = N_("Choose only from the workflows offered.")


@dataclasses.dataclass(frozen=True)
class SelectableWorkflow:
    id: int
    name: str


@dataclasses.dataclass(frozen=True)
class SelectableProject:
    """A project a key may be limited to, with its workflows (by name), as the dialogs offer them."""

    id: int
    label: str
    kind: str
    workflows: list[SelectableWorkflow]


def selectable(db: Session, actor: User, kind: str) -> list[SelectableProject]:
    """What a key of `kind` made or changed by `actor` may be limited to (see the module)."""
    shared: list[Project] = []
    if kind == "service":
        found = list(db.scalars(select(Project).where(Project.kind == "team", Project.deleted_at.is_(None))
                                .order_by(Project.name_key, Project.id)))
    else:
        found = projects.visible_projects(db, actor)
        # The projects of workflows granted to the actor alone (W3), with only those workflows.
        seen = {project.id for project in found}
        shared = [project for project in db.scalars(
            select(Project).join(Workflow, Workflow.project_id == Project.id)
            .where(projects.shared_condition(actor), projects.LIVE_WORKFLOW, Project.deleted_at.is_(None))
            .distinct().order_by(Project.name_key, Project.id)) if project.id not in seen]
    ids = [project.id for project in found]
    workflows: dict[int, list[SelectableWorkflow]] = {project.id: [] for project in [*found, *shared]}
    if ids:
        for workflow_id, project_id, name in db.execute(
                select(Workflow.id, Workflow.project_id, Workflow.name).where(Workflow.project_id.in_(ids),
                                                                             projects.LIVE_WORKFLOW)
                .order_by(Workflow.name_key, Workflow.id)):
            workflows[project_id].append(SelectableWorkflow(workflow_id, name))
    if shared:
        for workflow_id, project_id, name in db.execute(
                select(Workflow.id, Workflow.project_id, Workflow.name).where(
                    Workflow.project_id.in_([project.id for project in shared]), projects.LIVE_WORKFLOW,
                    projects.shared_condition(actor)).order_by(Workflow.name_key, Workflow.id)):
            workflows[project_id].append(SelectableWorkflow(workflow_id, name))
    found = [*found, *shared]
    return [SelectableProject(project.id, projects.label(project, actor), project.kind, workflows[project.id])
            for project in found]


def _offered(db: Session, actor: User, kind: str) -> tuple[set[int], set[int]]:
    """The ids of the projects and the workflows selectable() offers."""
    offered = selectable(db, actor, kind)
    return ({project.id for project in offered},
            {workflow.id for project in offered for workflow in project.workflows})


def _ids(values: Iterable[object]) -> list[int] | None:
    """Whole numbers, each once, in their order; None when any is something else."""
    found: list[int] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, int) or not projects.known_id(value):
            return None
        if value not in found:
            found.append(value)
    return found


def checked(db: Session, actor: User, kind: str, project_ids: Iterable[object], workflow_ids: Iterable[object]
            ) -> tuple[list[int], list[int], list[FieldProblem]]:
    """The chosen ids and their problems (see the module)."""
    offered_projects, offered_workflows = _offered(db, actor, kind)
    chosen_projects, chosen_workflows = _ids(project_ids), _ids(workflow_ids)
    problems = []
    if chosen_projects is None or not set(chosen_projects) <= offered_projects:
        problems.append(FieldProblem("projects", PROJECT_NOT_OFFERED))
    if chosen_workflows is None or not set(chosen_workflows) <= offered_workflows:
        problems.append(FieldProblem("workflows", WORKFLOW_NOT_OFFERED))
    return chosen_projects or [], chosen_workflows or [], problems


def kept(db: Session, actor: User, key: ApiKey) -> tuple[list[int], list[int]]:
    """The key's choices that `actor` is not offered now (in the trash, gone from their lists, or
    out of their reach): a form cannot send them, so a change of the rights keeps them (I1)."""
    offered_projects, offered_workflows = _offered(db, actor, key.kind)
    project_ids, workflow_ids = chosen(db, key.id)
    return ([project_id for project_id in project_ids if project_id not in offered_projects],
            [workflow_id for workflow_id in workflow_ids if workflow_id not in offered_workflows])


def hidden(db: Session, actor: User, key: ApiKey) -> int:
    """How many of the key's choices the dialog cannot show `actor` (kept())."""
    project_ids, workflow_ids = kept(db, actor, key)
    return len(project_ids) + len(workflow_ids)


def chosen(db: Session, key_id: int) -> tuple[list[int], list[int]]:
    """The projects and workflows a key is limited to now, by id."""
    return (list(db.scalars(select(ApiKeyProject.project_id).where(ApiKeyProject.key_id == key_id)
                            .order_by(ApiKeyProject.project_id))),
            list(db.scalars(select(ApiKeyWorkflow.workflow_id).where(ApiKeyWorkflow.key_id == key_id)
                            .order_by(ApiKeyWorkflow.workflow_id))))


def store(db: Session, key: ApiKey, project_ids: list[int], workflow_ids: list[int]) -> None:
    """Limit the key to these (both empty: not limited)."""
    db.execute(delete(ApiKeyProject).where(ApiKeyProject.key_id == key.id))
    db.execute(delete(ApiKeyWorkflow).where(ApiKeyWorkflow.key_id == key.id))
    db.add_all([ApiKeyProject(key_id=key.id, project_id=project_id) for project_id in project_ids])
    db.add_all([ApiKeyWorkflow(key_id=key.id, workflow_id=workflow_id) for workflow_id in workflow_ids])
    key.limited = bool(project_ids or workflow_ids)
    db.flush()


def limit_of(db: Session, key: ApiKey) -> KeyLimit | None:
    """What a request with the key reads within; None for a key not limited."""
    if not key.limited:
        return None
    project_ids, workflow_ids = chosen(db, key.id)
    return KeyLimit(frozenset(project_ids), frozenset(workflow_ids))


def counts(db: Session, key_ids: list[int]) -> dict[int, tuple[int, int]]:
    """{key id: (projects, workflows)} of the limited keys among `key_ids` (the lists of keys, K8)."""
    if not key_ids:
        return {}
    found: dict[int, list[int]] = {}
    live = ((ApiKeyProject, Project, ApiKeyProject.project_id == Project.id, Project.deleted_at.is_(None)),
            (ApiKeyWorkflow, Workflow, ApiKeyWorkflow.workflow_id == Workflow.id, Workflow.deleted_at.is_(None)))
    for table, model, joined, alive in live:  # what is in the trash reads nothing, so it does not count (M7)
        for key_id, number in db.execute(select(table.key_id, func.count()).join(model, joined)
                                         .where(table.key_id.in_(key_ids), alive).group_by(table.key_id)):
            found.setdefault(key_id, [0, 0])[0 if table is ApiKeyProject else 1] = number
    return {key_id: (pair[0], pair[1]) for key_id, pair in found.items()}
