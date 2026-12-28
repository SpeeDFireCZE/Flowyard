# SPDX-License-Identifier: AGPL-3.0-or-later
"""Saving a workflow's definition from the editor (design of the editor, E4; design 0.1, M22).

The editor opens the newest saved version (latest). Save to UAT keeps an unfinished workflow and
answers its warnings; Save to production wants it complete (definitions.check, full). Each save
makes a new version, unless the content is that of the newest version, which the environment then
points to. A save carries the number of the version the editor started from: when a newer one
was saved meanwhile, Conflict says which, by whom and when, and nothing is stored (the editor shows
the changes and offers a merge, E6). A webhook's path is unique in its environment (the table
webhook_paths): a path another workflow holds there, in the trash too, is refused, naming that
workflow only to who sees it; a workflow holds a path once. An editor or owner of the workflow saves (W2); the workflow's
row is locked while the newest number is compared, so two saves at once are one after the other."""
from __future__ import annotations

import copy
import dataclasses
from collections import defaultdict
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import delete as delete_rows
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, authors, definitions, step_versions, strict_json, workflow_drafts, workflows
from .credentials import service as credentials
from .db import savepoint
from .i18n_keys import N_
from .models import User, WebhookPath, Workflow, WorkflowVersion, WorkflowVersionNote, utcnow
from .models.workflows import MAX_VERSION_NOTE, MAX_VERSION_TITLE, MAX_WEBHOOK_PATH, PATH_KINDS
from .principals import Viewer
from .projects import NotFound
from .runs import failure_actions, form_logins, pins, webhook_tokens
from .text_keys import LINE_BREAKS, folded_path, free_path, one_line_break, without_control_characters

PATH_TAKEN = N_("The workflow “{name}” has this path in this environment already.")
PATH_TAKEN_HIDDEN = N_("Another workflow has this path in this environment already.")
PATH_TWICE = N_("Another webhook step of this workflow has this path.")


class Conflict(Exception):
    """A newer version than the one the editor started from was saved meanwhile."""

    def __init__(self, newer: int, saved_by: str | None, saved_at: datetime) -> None:
        super().__init__(f"version {newer} was saved meanwhile")
        self.newer, self.saved_by, self.saved_at = newer, saved_by, saved_at


class DefinitionRefused(Exception):
    """The definition cannot be saved there: its problems, by step."""

    def __init__(self, problems: list[definitions.Problem]) -> None:
        super().__init__("; ".join(problem.message for problem in problems))
        self.problems = problems


class CredentialsRefused(DefinitionRefused):
    """Its steps name credentials the saver may not use: the editor asks whether to save it without them."""


@dataclasses.dataclass(frozen=True)
class SaveResult:
    number: int
    warnings: list[definitions.Problem]


def _newest(db: Session, workflow_id: int) -> WorkflowVersion:
    return db.scalar(select(WorkflowVersion).where(WorkflowVersion.workflow_id == workflow_id)
                     .order_by(WorkflowVersion.number.desc()).limit(1))


def latest(db: Session, viewer: Viewer, workflow_id: int) -> tuple[WorkflowVersion, Workflow]:
    """The newest saved version of a workflow the viewer sees (NotFound otherwise), and the workflow."""
    workflow = workflows.get_visible(db, viewer, workflow_id)
    return _newest(db, workflow.id), workflow


def history(db: Session, viewer: Viewer, workflow_id: int) -> list[dict[str, Any]]:
    """The saved versions of a workflow the viewer sees, the newest first (plan 30): number, who, when, and
    whether it is the one in UAT or production."""
    workflow = workflows.get_visible(db, viewer, workflow_id)
    rows = db.execute(select(WorkflowVersion.id, WorkflowVersion.number, WorkflowVersion.saved_at, User.name,
                             WorkflowVersionNote.title, WorkflowVersionNote.note)
                      .outerjoin(User, User.id == WorkflowVersion.saved_by)
                      .outerjoin(WorkflowVersionNote, WorkflowVersionNote.version_id == WorkflowVersion.id)
                      .where(WorkflowVersion.workflow_id == workflow.id).order_by(WorkflowVersion.number.desc())).all()
    return [{"number": row.number, "saved_at": row.saved_at.isoformat() if row.saved_at else None,
             "saved_by": row.name, "title": row.title, "note": row.note, "uat": row.id == workflow.uat_version_id,
             "production": row.id == workflow.production_version_id} for row in rows]


def version(db: Session, viewer: Viewer, workflow_id: int, number: int) -> WorkflowVersion:
    """One version of a workflow the viewer sees; NotFound for any other number."""
    workflow = workflows.get_visible(db, viewer, workflow_id)
    found = db.scalar(select(WorkflowVersion).where(WorkflowVersion.workflow_id == workflow.id,
                                                    WorkflowVersion.number == number)) \
        if isinstance(number, int) and 0 < number < 2**31 else None
    if found is None:
        raise NotFound()
    return found


def _hooks(definition: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(step id, folded path, kind) of the definition's webhooks and forms with a path."""
    return [(node["id"], folded_path(node.get("params", {}).get("path")), PATH_KINDS[node.get("type")])
            for node in definition.get("nodes", [])
            if node.get("type") in PATH_KINDS and folded_path(node.get("params", {}).get("path"))]


def free_paths(db: Session, definition: dict[str, Any]) -> list[tuple[str, str, str]]:
    """The starts of a file whose path another workflow holds, in either environment, get the first free one with a number behind
    it, in place: (the step's id, the path it had, its path now) of each. A file imported twice was refused (review of plan 89)."""
    changed, steps = [], {node["id"]: node for node in definition["nodes"]}
    hooks = _hooks(definition)
    ours: dict[str, set[str]] = defaultdict(set)  # the paths of the file, by their kind
    for _node_id, folded, kind in hooks:
        ours[kind].add(folded)
    for node_id, folded, kind in hooks:
        begins = folded[:MAX_WEBHOOK_PATH - 10]  # so does each with a number behind it, which may cut the end off
        theirs = set(db.scalars(select(WebhookPath.path).where(
            WebhookPath.kind == kind, WebhookPath.path.startswith(begins, autoescape=True))))
        if folded not in theirs:
            continue
        params = steps[node_id]["params"]
        path = params["path"].strip().strip("/")
        params["path"] = free_path(path, theirs | ours[kind], MAX_WEBHOOK_PATH)
        ours[kind].add(folded_path(params["path"]))
        changed.append((node_id, path, params["path"]))
    return changed


def _taken_problem(db: Session, actor: User, node_id: str, holder: int) -> definitions.Problem:
    try:
        name = workflows.get_visible(db, actor, holder).name
    except NotFound:  # not the actor's to see (or in the trash, holding it for a restore)
        return definitions.Problem(node_id, "path", PATH_TAKEN_HIDDEN)
    return definitions.Problem(node_id, "path", PATH_TAKEN, {"name": name})


def _hold_paths(db: Session, actor: User, workflow: Workflow, target: str, definition: dict[str, Any]) -> None:
    """Give the workflow the paths of the definition's webhooks in the environment (and let go of
    the others): DefinitionRefused when one is twice in it, or another workflow holds one. The
    unique index decides two saves at once: the second meets the first's row and is refused."""
    hooks = _hooks(definition)
    seen: dict[tuple[str, str], list[str]] = {}
    for node_id, path, kind in hooks:
        seen.setdefault((kind, path), []).append(node_id)
    twice = [definitions.Problem(node_id, "path", PATH_TWICE) for ids in seen.values() if len(ids) > 1 for node_id in ids]
    if twice:
        raise DefinitionRefused(twice)
    holders = {(row.kind, row.path): row.workflow_id for row in db.execute(
        select(WebhookPath.kind, WebhookPath.path, WebhookPath.workflow_id).where(
            WebhookPath.environment == target, WebhookPath.path.in_({path for _kind, path in seen}),
            WebhookPath.workflow_id != workflow.id))} if seen else {}
    taken = [_taken_problem(db, actor, node_id, holders[(kind, path)]) for node_id, path, kind in hooks
             if (kind, path) in holders]
    if taken:
        raise DefinitionRefused(taken)
    try:
        with savepoint(db):
            db.execute(delete_rows(WebhookPath).where(WebhookPath.workflow_id == workflow.id,
                                                      WebhookPath.environment == target))
            db.add_all([WebhookPath(workflow_id=workflow.id, environment=target, path=path, node_id=node_id, kind=kind)
                        for node_id, path, kind in hooks])
            db.flush()
    except IntegrityError:  # another save took one meanwhile
        raise DefinitionRefused([definitions.Problem(node_id, "path", PATH_TAKEN_HIDDEN) for node_id, _path_, _kind in hooks]) \
            from None


def _note(db: Session, version_id: int, title: str | None, note: str | None) -> None:
    """A version's name and notes, kept beside it (none: no row)."""
    found = db.get(WorkflowVersionNote, version_id)
    if title is None and note is None:
        if found is not None:
            db.delete(found)
        return
    if found is None:
        db.add(WorkflowVersionNote(version_id=version_id, title=title, note=note))
    else:
        found.title, found.note = title, note


def _words(value: Any, longest: int, allowed: frozenset[str] = frozenset()) -> str | None:
    """A version's name or notes as kept: without control characters (security review of 7. 12.: a NUL was a server
    error on PostgreSQL; `allowed`: the notes' line breaks), trimmed, at most `longest` characters, None when empty."""
    text = without_control_characters(one_line_break(str(value or "")), allowed=allowed).strip()[:longest]
    return text or None


def save(db: Session, actor: User, workflow_id: int, *, target: Literal["uat", "production"], base_version: int,
         definition: Any, ip: str | None = None, title: str | None = None, note: str | None = None,
         page: workflow_drafts.Page | None = None) -> SaveResult:
    """Save the editor's content to UAT or production (see the module). `title` and `note`: the version's name and
    notes given at the save (the owner, 7. 12.); a save of the same content gives them to the version it stays on
    only when it has none.
    The saver's draft of the workflow ends with it; one that another page of theirs keeps (`page`: the one that saves)
    stays (workflow_drafts). To production what the session holds is committed first: the check compiles code, and nothing
    of the database is held meanwhile."""
    definition = step_versions.upgrade(definition)  # steps of an older version kept as they are now (plan 66)
    workflow = workflows.get_as(db, actor, workflow_id, "editor")
    if target == "production":
        db.commit()
    errors, warnings = definitions.check(definition, full=target == "production")
    if errors:
        raise DefinitionRefused(errors)
    workflows.hold(db, workflow.id)
    if target == "production":  # what was read before the check may have changed during it
        db.expire(workflow)
        workflow = workflows.get_as(db, actor, workflow_id, "editor")
    newest = _newest(db, workflow.id)
    if newest.number != base_version:
        saver = db.get(User, newest.saved_by) if newest.saved_by is not None else None
        raise Conflict(newest.number, saver.name if saver else None, newest.saved_at)
    # the same content over an author who is gone (turned off or deleted, or an action on failure nobody chose) is
    # the saver's from now on (plan 82: the workflow asked to be saved again): a version of its own, every credential
    # and every action on failure of it chosen anew, by the saver
    there = step_versions.upgrade(newest.definition)
    takes_over = strict_json.same_after_a_browser(there, definition) and authors.gone(db, newest)
    definition, refused = failure_actions.hold(db, actor, workflow, definition,
                                               None if takes_over else newest.definition)
    if refused:
        raise DefinitionRefused(refused)
    # no new version: its author stays who it was, and its credentials with them; not one whose author may not use them (any
    # more), which would only fail: that is the saver's from now on too
    stays = not takes_over and strict_json.same_after_a_browser(there, definition) \
        and not credentials.unusable(db, db.get(User, newest.saved_by), definition, workflow.id)
    if not stays and (others := credentials.unusable(db, actor, definition, workflow.id)):
        raise CredentialsRefused(others)
    _hold_paths(db, actor, workflow, target, definition)
    if stays:
        chosen = newest
    else:
        chosen = WorkflowVersion(workflow_id=workflow.id, number=newest.number + 1, definition=copy.deepcopy(definition),
                                 saved_by=actor.id, saved_at=utcnow())
        db.add(chosen)
        db.flush()
    # a version's name and notes are those it was made with: a save that stays on it gives them only to one that
    # has none (review of 7. 12.: a promotion renamed it to the dialog's "Version N+1")
    kept = chosen is newest and db.get(WorkflowVersionNote, chosen.id) is not None
    named = None if kept else _words(title, MAX_VERSION_TITLE)
    if (title is not None or note is not None) and not kept:
        _note(db, chosen.id, named, _words(note, MAX_VERSION_NOTE, LINE_BREAKS))
    if target == "uat":
        workflow.uat_version_id = chosen.id
    else:
        workflow.production_version_id = chosen.id
    workflow.updated_at, workflow.updated_by = utcnow(), actor.id
    db.flush()
    db.expire(workflow, ["uat_version", "production_version"])  # read again from the ids just set
    audit.record(db, f"workflow.saved_to_{target}", actor=actor, target_type="workflow", target_id=workflow.id,
                 details={"version": chosen.number, **({"title": named} if named else {})}, ip=ip)
    workflow_drafts.end(db, workflow.id, actor.id, page)
    webhook_tokens.tidy(db, actor, workflow, newest.saved_at, ip=ip)
    form_logins.tidy(db, workflow, newest.saved_at)
    pins.drop_all(db, actor, workflow.id, ip=ip)  # for trying out: gone at a save (the owner, 11. 12. 2026)
    changed_actions = failure_actions.changes(newest.definition, definition)
    if changed_actions:
        audit.record(db, "workflow.failure_action_set", actor=actor, target_type="workflow", target_id=workflow.id,
                     details=changed_actions, ip=ip)
    return SaveResult(chosen.number, warnings)


