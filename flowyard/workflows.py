# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workflows: the overview's list and every change to a workflow.

A workflow is visible when its project is (flowyard.projects decides that, R3 and R5) or when it is
granted to the viewer (design of roles and workflow permissions, W3; readable_condition); what
somebody may not see is NotFound. A change needs the role editor on the workflow, a copy an editor
of its project, a move and a delete its owner (and a move an editor of the other project; W2,
flowyard.roles): a lower role is roles.Forbidden, checked before the values of the change. Lists sort and search by the
folded names (R7), so they and their pages are the same on SQLite and PostgreSQL. Every change records an audit event in
the caller's transaction; a save that changes nothing records nothing. A workflow or project that another request deletes
between the check and the write is NotFound too (projects.not_found_if_gone). The tags are in flowyard.workflow_tags."""
from __future__ import annotations

import copy
import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import ColumnElement, Select, String, and_, cast, exists, false, func, or_, select
from sqlalchemy import update as update_rows
from sqlalchemy.orm import Session, joinedload, selectinload

from . import audit, authors, i18n, instance_settings, projects, roles, workflow_tags
from .db import begin_writing
from .i18n_keys import N_
from .models import (EMPTY_DEFINITION, MAX_WORKFLOW_DESCRIPTION, MAX_WORKFLOW_NAME, Credential, Execution,
                     Project, Tag, User, Workflow, WorkflowTag, WorkflowVersion, utcnow)
from .models.workflows import MAX_WORKFLOW_NAME_KEY, PATH_KINDS
from .principals import Viewer
from .projects import FieldProblem, Invalid, NotFound
from .text_keys import fold, has_control_characters, one_line_break
from .workflow_tags import visible_tags
from .whole_numbers import WHOLE_NUMBER

__all__ = ["PAGE_SIZE", "FieldProblem", "Filters", "Invalid", "NotFound", "Page", "create", "delete", "duplicate",
           "failure_workflow_choices", "get_as", "get_visible", "list_visible", "move", "switch",
           "update", "visible_tags"]

PAGE_SIZE = 50
COPY_NAME = N_("{name} (copy)")
MOVE_KEEPS_CREDENTIALS = N_("This workflow has credentials of its own that you do not manage. Ask an owner of its "
                            "project to move it.")

# The orders of the list; the last key is the id, so equal values keep one order on every page.
ORDERS = {
    "updated": (Workflow.updated_at.desc(), Workflow.id.desc()),
    "name": (Workflow.name_key, Workflow.name, Workflow.id),
    "created": (Workflow.created_at.desc(), Workflow.id.desc()),
}


@dataclass
class Filters:
    """What the overview's list shows: a search in the names of workflows and their tags, one
    project, one tag, the order, the page (from 1), and `mine`: only the projects the viewer owns
    (P4; the overview offers it to the admins of the instance)."""

    q: str = ""
    project_id: int | None = None
    tag: str = ""
    sort: Literal["updated", "name", "created"] = "updated"  # anything else: "updated"
    page: int = 1
    mine: bool = False
    size: int | None = None  # workflows a page: None the API's PAGE_SIZE, the pages' a choice of the list (plan 50)


@dataclass
class Page:
    """One page of the list. `page` is the page shown: one past the end shows the last."""

    items: list[Workflow]
    total: int
    page: int
    pages: int


def _shown_with_it() -> tuple:
    """What the pages and the API show of a workflow, loaded with it (it is used after the
    session ends): its project with the project's owner (for the label), its tags, the numbers of
    its versions and who created and changed it."""
    return (joinedload(Workflow.project).joinedload(Project.owner), selectinload(Workflow.tags),
            joinedload(Workflow.uat_version).load_only(WorkflowVersion.id, WorkflowVersion.number),
            joinedload(Workflow.production_version).load_only(WorkflowVersion.id, WorkflowVersion.number),
            joinedload(Workflow.created_by_user), joinedload(Workflow.updated_by_user))


def _with_project() -> Select:
    return select(Workflow).join(Project, Workflow.project_id == Project.id)


def _has_tag(condition) -> Any:
    return exists().where(WorkflowTag.workflow_id == Workflow.id, WorkflowTag.tag_id == Tag.id, condition)


def readable_condition(viewer: Viewer, *, include_others_personal: bool) -> ColumnElement[bool]:
    """The workflows the viewer reads, as a condition on Workflow joined with its Project: those of
    the projects they see and those granted to them (design of roles and workflow permissions,
    W3), within projects.workflow_condition (none in the trash; a key's selection). The one rule
    every read of workflows goes through."""
    return and_(or_(projects.visible_condition(viewer, include_others_personal=include_others_personal),
                    projects.shared_condition(viewer)), projects.workflow_condition(viewer))


def _conditions(db: Session, viewer: Viewer, filters: Filters) -> list:
    if filters.project_id is not None:
        # One project, which the viewer must see: a workflow granted alone does not bring its project.
        conditions = [Workflow.project_id == projects.get_visible(db, viewer, filters.project_id).id,
                      projects.workflow_condition(viewer)]
    else:
        conditions = [readable_condition(viewer, include_others_personal=False)]
    if filters.mine:
        conditions.append(projects.owned_workflow_condition(viewer))
    if has_control_characters(filters.q) or has_control_characters(filters.tag):
        # No name or tag holds one (they are refused there), and PostgreSQL would refuse a NUL
        # even as a parameter: such a search or tag finds nothing, on both databases.
        return [*conditions, false()]
    query = fold(filters.q)
    if query:
        # autoescape: a % or _ in the search is that character, not a wildcard.
        conditions.append(or_(Workflow.name_key.contains(query, autoescape=True),
                              _has_tag(Tag.name_key.contains(query, autoescape=True))))
    tag = fold(filters.tag)
    if tag:
        conditions.append(_has_tag(Tag.name_key == tag))
    return conditions


def list_visible(db: Session, viewer: Viewer, filters: Filters) -> Page:
    """The viewer's workflows that match the filters, one page of them. Without a project: those of
    the default lists' projects (an admin's: its own personal project and the team projects) and
    those granted to the viewer (W3); with one: that project, if the viewer may see it at all
    (NotFound otherwise)."""
    conditions = _conditions(db, viewer, filters)
    total = db.scalar(select(func.count()).select_from(_with_project().where(*conditions).subquery()))
    size = max(1, filters.size or PAGE_SIZE)
    pages = max(1, math.ceil(total / size))
    page = min(max(filters.page, 1), pages)
    items = db.scalars(_with_project().where(*conditions).options(*_shown_with_it())
                       .order_by(*ORDERS.get(filters.sort, ORDERS["updated"]))
                       .limit(size).offset((page - 1) * size))
    return Page(items=list(items), total=total, page=page, pages=pages)


def choices(db: Session, viewer: Viewer, limit: int = 500) -> list[tuple[int, str, Project]]:
    """(id, name, project) of the workflows the viewer reads, for a filter's choice (Insights; the owner, 30. 11.):
    by project, then name; at most `limit`."""
    rows = db.execute(select(Workflow.id, Workflow.name, Project)
                      .join(Project, Workflow.project_id == Project.id)
                      .where(readable_condition(viewer, include_others_personal=False))
                      .order_by(Project.name_key, Workflow.name_key).limit(limit)).all()
    return [(row[0], row[1], row[2]) for row in rows]


def get_visible(db: Session, viewer: Viewer, workflow_id: int) -> Workflow:
    """The workflow, if the viewer may see its project (a direct link: an admin any) or it is
    granted to them (W3); otherwise NotFound."""
    workflow = None
    if projects.known_id(workflow_id):
        workflow = db.scalar(_with_project().options(*_shown_with_it()).where(
            Workflow.id == workflow_id, readable_condition(viewer, include_others_personal=True)))
    if workflow is None:
        raise NotFound()
    return workflow


def get_as(db: Session, actor: User, workflow_id: int, minimum: str) -> Workflow:
    """The workflow, if the actor sees it (NotFound) and holds the role `minimum` on it (Forbidden): an
    editor changes it, an owner moves and deletes it (W2)."""
    workflow = get_visible(db, actor, workflow_id)
    roles.require_workflow(db, actor, workflow, minimum)
    return workflow


def hold(db: Session, workflow_id: int) -> None:
    """Lock the workflow's row until the transaction ends and read it again: NotFound when it went
    to the trash meanwhile. The row alone: PostgreSQL refuses FOR UPDATE on the outer joins the workflow is loaded with."""
    begin_writing(db)
    if not db.scalar(select(Workflow.deleted_at.is_(None)).where(Workflow.id == workflow_id).with_for_update()):
        raise NotFound()


def _reloaded(db: Session, workflow_id: int) -> Workflow:
    """The workflow after a change, with what _shown_with_it() loads read again."""
    return db.scalar(select(Workflow).where(Workflow.id == workflow_id).options(*_shown_with_it())
                     .execution_options(populate_existing=True))


def _name(name: str) -> tuple[str, list[FieldProblem]]:
    name = name.strip()
    return name, projects.name_problems(name, max_length=MAX_WORKFLOW_NAME, max_key_length=MAX_WORKFLOW_NAME_KEY)


def _insert(db: Session, actor: User, *, project_id: int, name: str, description: str,
            definition: dict[str, Any], tags: list[Tag]) -> Workflow:
    """A new workflow with version 1 of `definition` (a copy) in UAT; production not deployed."""
    now = utcnow()
    workflow = Workflow(project_id=project_id, name=name, name_key=fold(name), description=description,
                        created_by=actor.id, updated_by=actor.id, created_at=now, updated_at=now)
    workflow.tags = list(tags)
    db.add(workflow)
    db.flush()
    version = WorkflowVersion(workflow_id=workflow.id, number=1, definition=copy.deepcopy(definition),
                              saved_by=actor.id, saved_at=now)
    db.add(version)
    db.flush()
    workflow.uat_version_id = version.id
    db.flush()
    return workflow


def create(db: Session, actor: User, *, name: str, project_id: int | None = None,
           ip: str | None = None) -> Workflow:
    """A new, empty workflow in a project the actor is an editor of (None: the actor's personal
    one, R1)."""
    if project_id is None:
        project = projects.ensure_personal_project(db, actor)
    else:
        project = projects.get_visible(db, actor, project_id)
    roles.require(db, actor, project, "editor")
    name, problems = _name(name)
    if problems:
        raise Invalid(problems)
    projects.lock_live(db, project.id)  # it cannot go to the trash while the workflow comes in (I2)
    with projects.not_found_if_gone(db, (Project, project.id)):
        workflow = _insert(db, actor, project_id=project.id, name=name, description="",
                           definition=EMPTY_DEFINITION, tags=[])
    audit.record(db, "workflow.created", actor=actor, target_type="workflow", target_id=workflow.id,
                 details={"name": name, "project_id": project.id}, ip=ip)
    return _reloaded(db, workflow.id)


def _record_update(db: Session, actor: User, workflow: Workflow, *, old_name: str, changed: list[str],
                   added: list[str], removed: list[str], ip: str | None) -> None:
    if workflow.name != old_name:
        audit.record(db, "workflow.renamed", actor=actor, target_type="workflow", target_id=workflow.id,
                     details={"from": old_name, "to": workflow.name}, ip=ip)
    if changed:
        details: dict[str, Any] = {"changed": changed}
        if "tags" in changed:
            details.update(tags_added=added, tags_removed=removed)
        if "files_kept_hours" in changed:  # what is deleted from now on
            details["files_kept_hours"] = workflow.files_kept_hours
        audit.record(db, "workflow.updated", actor=actor, target_type="workflow", target_id=workflow.id,
                     details=details, ip=ip)


TIME_SAVED_RANGE = (0, 1440)
FILES_KEPT_RANGE = (0, 24 * 365)  # hours the files of its runs stay once a run ended (plan 90)
KEEP: Any = object()  # a value left as it is


def update(db: Session, actor: User, workflow_id: int, *, name: str, description: str, tags: list[str],
           time_saved_minutes: int | None = None, files_kept_hours: int | None = KEEP, ip: str | None = None,
           also: Iterable[FieldProblem] = ()) -> Workflow:
    """Change a workflow's name, description and tags (normalized: trimmed, one per folded name,
    at most workflow_tags.MAX_TAGS) and the minutes a successful production run saves (insights,
    design of runs B8; None keeps them), and how many hours the files of its runs stay (plan 90; None: as long as the
    run). Records workflow.renamed and workflow.updated, each only for what changed; tags no workflow has any more are
    deleted. `also`: what the caller found wrong in what was typed, refused with the rest."""
    workflow = get_as(db, actor, workflow_id, "editor")
    name, problems = _name(name)
    description = one_line_break(description).strip()
    wanted, tag_problems = workflow_tags.normalize(tags)
    problems += projects.description_problems(description, max_length=MAX_WORKFLOW_DESCRIPTION) + tag_problems
    low, high = TIME_SAVED_RANGE
    if time_saved_minutes is not None and not low <= time_saved_minutes <= high:
        problems.append(FieldProblem("time_saved_minutes", WHOLE_NUMBER, {"low": low, "high": high}))
    low, high = FILES_KEPT_RANGE
    if files_kept_hours is not KEEP and files_kept_hours is not None and not low <= files_kept_hours <= high:
        problems.append(FieldProblem("files_kept_hours", WHOLE_NUMBER, {"low": low, "high": high}))
    problems += also
    if problems:
        raise Invalid(problems)
    hold(db, workflow.id)  # one Save after the other (a double click): the second gave it the first one's new tags again
    workflow = _reloaded(db, workflow.id)
    minutes = workflow.time_saved_minutes if time_saved_minutes is None else time_saved_minutes
    hours = workflow.files_kept_hours if files_kept_hours is KEEP else files_kept_hours
    old_tags = {tag.name_key: tag for tag in workflow.tags}
    removed = [old_tags[key] for key in sorted(old_tags) if key not in wanted]
    added_keys = [key for key in sorted(wanted) if key not in old_tags]
    changed = [field for field, differs in (("description", description != workflow.description),
                                            ("tags", bool(removed or added_keys)),
                                            ("time_saved_minutes", minutes != workflow.time_saved_minutes),
                                            ("files_kept_hours", hours != workflow.files_kept_hours))
               if differs]
    old_name = workflow.name
    if name == old_name and not changed:
        return workflow
    with projects.not_found_if_gone(db, (Workflow, workflow.id)):
        if "tags" in changed:
            workflow.tags = workflow_tags.resolve(db, wanted, [tag.id for tag in removed])
        workflow.name, workflow.name_key, workflow.description = name, fold(name), description
        workflow.time_saved_minutes, workflow.files_kept_hours = minutes, hours
        workflow.updated_at, workflow.updated_by = utcnow(), actor.id
        db.flush()
        workflow_tags.drop_orphans(db, [tag.id for tag in removed])
    added = [tag.name for tag in workflow.tags if tag.name_key in added_keys]
    _record_update(db, actor, workflow, old_name=old_name, changed=changed, added=added,
                   removed=[tag.name for tag in removed], ip=ip)
    return _reloaded(db, workflow.id)


def _copy_name(name: str, language: str) -> str:
    """"{name} (copy)" in `language`, the name shortened until the copy fits its columns."""
    while True:
        copied = i18n.translate_with(COPY_NAME, language, name=name)
        excess = max(len(copied) - MAX_WORKFLOW_NAME, len(fold(copied)) - MAX_WORKFLOW_NAME_KEY)
        if excess <= 0 or not name:
            return copied[:MAX_WORKFLOW_NAME]
        name = name[:-excess].rstrip()


def _without_webhook_paths(definition: dict[str, Any]) -> dict[str, Any]:
    """A copy of the definition whose webhooks have no path: a path belongs to one workflow of an
    environment (design of the editor, E4), so a copy gets one of its own when it is saved."""
    copied = copy.deepcopy(definition)
    for node in copied.get("nodes", []):
        if isinstance(node, dict) and node.get("type") in PATH_KINDS and isinstance(node.get("params"), dict):
            node["params"]["path"] = ""
    return copied


def duplicate(db: Session, actor: User, workflow_id: int, *, ip: str | None = None) -> Workflow:
    """A copy in the same project with the same description and tags, named "{name} (copy)" in the
    instance's language; its version 1 is a copy of the UAT definition, without the credentials the actor may not use,
    production not deployed."""
    source = get_visible(db, actor, workflow_id)
    # A copy is a new workflow of the project: an editor of the project makes it, not somebody granted
    # this workflow alone (W3), who sees the workflow and so is refused, not told it is gone.
    in_project = roles.effective_role(db, actor, source.project)
    if not roles.at_least(in_project, "editor"):
        raise roles.Forbidden(roles.ROLE_TOO_LOW if in_project else roles.COPY_NEEDS_THE_PROJECT)
    name = _copy_name(source.name, instance_settings.instance_language(db))
    definition = EMPTY_DEFINITION
    if source.uat_version_id is not None:
        definition = db.scalar(select(WorkflowVersion.definition).where(WorkflowVersion.id == source.uat_version_id))
        if definition is None:  # the source was deleted meanwhile, its versions with it
            raise NotFound()
        definition = _without_webhook_paths(definition)
        from .credentials import service as credentials  # these read this module
        from .runs import failure_actions

        definition = failure_actions.for_copy(db, actor, definition)  # who chose a workflow on failure
        definition = credentials.for_copy(db, actor, definition)
    projects.lock_live(db, source.project_id)
    with projects.not_found_if_gone(db, (Workflow, source.id), (Project, source.project_id)):
        tags = workflow_tags.resolve(db, {tag.name_key: tag.name for tag in source.tags})
        copied = _insert(db, actor, project_id=source.project_id, name=name, description=source.description,
                         definition=definition, tags=tags)
        copied.files_kept_hours = source.files_kept_hours
    audit.record(db, "workflow.duplicated", actor=actor, target_type="workflow", target_id=copied.id,
                 details={"source_id": source.id, "name": name}, ip=ip)
    return _reloaded(db, copied.id)


def move(db: Session, actor: User, workflow_id: int, project_id: int, *, ip: str | None = None) -> Workflow:
    """Move a workflow into another project; the actor owns the workflow (W2) and is an editor of
    the other project (a project the actor does not see: NotFound, a lower role: Forbidden;
    nothing moves, nothing is recorded). Its grants (W3) go with it."""
    workflow = get_as(db, actor, workflow_id, "owner")
    target = projects.get_visible(db, actor, project_id)
    roles.require(db, actor, target, "editor")
    if target.id == workflow.project_id:
        return workflow
    from .credentials import access as credential_access  # the credentials read the workflows

    # its own credentials go with it: only with somebody who manages them (audit of 5. 12., access I1: an owner of
    # the workflow alone took them into a project of their own, and the secrets with them)
    for credential in db.scalars(select(Credential).where(Credential.workflow_id == workflow.id)):
        if not credential_access.may_manage(db, actor, credential):
            raise roles.Forbidden(MOVE_KEEPS_CREDENTIALS)
    old_project_id = workflow.project_id
    projects.lock_live(db, target.id)
    with projects.not_found_if_gone(db, (Workflow, workflow.id), (Project, target.id)):
        workflow.project_id, workflow.updated_at, workflow.updated_by = target.id, utcnow(), actor.id
        db.flush()
    authors.forget_roles(db, workflow.id)  # a deleted author's role was for the old project (plan 82)
    from .credentials.cleanup import move_with_workflow  # the credentials read the workflows

    move_with_workflow(db, actor, workflow.id, target.id, ip)  # its own credentials go with it (plan 24)
    audit.record(db, "workflow.moved", actor=actor, target_type="workflow", target_id=workflow.id,
                 details={"from": old_project_id, "to": target.id}, ip=ip)
    projects.trash_if_left_empty(db, old_project_id, actor.id, ip=ip)  # a deleted user's, emptied (11. 12.)
    return _reloaded(db, workflow.id)


PRODUCTION_FIRST = N_("Save it to production first.")


def switch(db: Session, actor: User, workflow_id: int, *, uat: bool | None = None, production: bool | None = None,
           ip: str | None = None) -> Workflow:
    """Turn the workflow's environments on or off (design of runs, B4): UAT and production (only with a version in
    it); None leaves one as it is. An editor and up; audit workflow.environment_switched with what changed. One turned
    off here stays off at the next save (`stopped`). Whether a schedule or a mailbox runs in UAT too is its step's switch
    (plan 28b)."""
    workflow = get_as(db, actor, workflow_id, "editor")
    if production and workflow.production_version_id is None:
        raise Invalid([FieldProblem("production", PRODUCTION_FIRST)])
    changed = {name: value for name, value in (("uat", uat), ("production", production))
               if value is not None and getattr(workflow, f"{name}_active") != value}
    for name, value in changed.items():
        setattr(workflow, f"{name}_active", value)
        setattr(workflow, f"{name}_stopped", not value)
    if changed:
        db.flush()
        audit.record(db, "workflow.environment_switched", actor=actor, target_type="workflow", target_id=workflow.id,
                     details=changed, ip=ip)
    return workflow


# An Action on failure that runs a workflow the saver may not choose (runs/failure_actions.py).
NOT_FOR_ERRORS = N_("Choose a workflow with the step On error in production, which you may run.")


def failure_workflow_choices(db: Session, viewer: Viewer, workflow: Workflow) -> list[tuple[int, str]]:
    """The workflows the viewer may choose for an Action on failure of this one's start steps (spec
    2026-11-28-flowyard-action-on-failure-design.md): another workflow they may run, with a step On
    error in production (runs/failure_actions.may_choose, for many at once)."""
    found = db.scalars(_with_project().options(*_shown_with_it()).where(
        readable_condition(viewer, include_others_personal=True), Workflow.id != workflow.id)
        .order_by(Workflow.name_key, Workflow.id)).all()
    if not found:
        return []
    # One query for the production definitions that may hold the step, one batch of roles (review
    # of plan 13, M4: not some queries for each workflow).
    holding = dict(db.execute(select(Workflow.id, WorkflowVersion.definition)
                              .join(WorkflowVersion, WorkflowVersion.id == Workflow.production_version_id)
                              .where(Workflow.id.in_([other.id for other in found]),
                                     cast(WorkflowVersion.definition, String).like('%errorTrigger%'))).all())
    with_step = [other for other in found if any(node.get("type") == "errorTrigger"
                                                 for node in (holding.get(other.id) or {}).get("nodes", []))]
    held = roles.workflow_roles(db, viewer, with_step)
    return [(other.id, other.name) for other in with_step if roles.at_least(held[other.id], "runner")]


def callable_workflow_choices(db: Session, viewer: Viewer, workflow: Workflow) -> list[tuple[int, str]]:
    """The workflows the viewer sees that Run a workflow of this one may run (plan 20): their UAT or
    production version starts with When a workflow calls, and it lets this one call (its project, or
    any workflow). Itself too: a workflow may call itself (runs/calls.py caps the depth)."""
    found = db.scalars(_with_project().options(*_shown_with_it()).where(
        readable_condition(viewer, include_others_personal=True)).order_by(Workflow.name_key, Workflow.id)).all()
    if not found:
        return []
    ids = [other.id for other in found]
    holding: dict[int, list[dict[str, Any]]] = {}
    for column in (Workflow.uat_version_id, Workflow.production_version_id):
        for other_id, content in db.execute(select(Workflow.id, WorkflowVersion.definition)
                                            .join(WorkflowVersion, WorkflowVersion.id == column)
                                            .where(Workflow.id.in_(ids),
                                                   cast(WorkflowVersion.definition, String).like('%calledByWorkflow%'))):
            holding.setdefault(other_id, []).extend(node for node in (content or {}).get("nodes", [])
                                                    if node.get("type") == "calledByWorkflow")
    open_to = [other for other in found
               if any((node.get("params") or {}).get("callers") == "any" or other.project_id == workflow.project_id
                      for node in holding.get(other.id, []))]
    held = roles.workflow_roles(db, viewer, open_to)  # only what they may run (review of plan 20, C1)
    return [(other.id, other.name) for other in open_to if roles.at_least(held[other.id], "runner")]


def delete(db: Session, actor: User, workflow_id: int, *, ip: str | None = None) -> None:
    """Move a workflow to the trash (R4; design of the trash, T2): nobody sees it any more, and it
    is switched off and out of production, so a restore brings it back to be deployed again. Its
    versions, tags and grants stay for a restore; flowyard.trash deletes them with it for good. An
    owner of the workflow deletes it (W2)."""
    workflow = get_as(db, actor, workflow_id, "owner")
    production = workflow.production_version_id
    # One statement, under the row's lock: another request that deleted it meanwhile changes no row.
    moved = db.execute(update_rows(Workflow).where(Workflow.id == workflow.id, Workflow.deleted_at.is_(None)).values(
        deleted_at=utcnow(), deleted_by=actor.id, uat_active=False, production_active=False,
        production_version_id=None).execution_options(synchronize_session="fetch")).rowcount
    if not moved:
        raise NotFound()
    # Its queued runs do not run any more; the running ones end (design of runs, B4). One that waited for an answer and
    # was woken is ended by the queue, which closes its request too (runs/queue.claim).
    db.execute(update_rows(Execution).where(Execution.workflow_id == workflow.id, Execution.status == "queued",
                                            Execution.started_at.is_(None))
               .values(status="canceled", finished_at=utcnow(), duration_ms=0)
               .execution_options(synchronize_session=False))
    audit.record(db, "workflow.trashed", actor=actor, target_type="workflow", target_id=workflow_id,
                 details={"name": workflow.name, "project_id": workflow.project_id, "production_version": production},
                 ip=ip)
