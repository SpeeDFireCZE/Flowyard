# SPDX-License-Identifier: AGPL-3.0-or-later
"""Saving a workflow's definition from the editor (design of the editor, E4; design 0.1, M22).

The editor opens the newest saved version (latest). Save to UAT keeps an unfinished workflow and
answers its warnings; Save to production wants it complete (definitions.check, full). Each save
makes a new version, unless the content is that of the newest version, which the environment then
points to. A save carries the number of the version the editor started from: when a newer one
was saved meanwhile, Conflict says which, by whom and when, and nothing is stored (the editor shows
the changes and offers a merge, E6). A webhook's path is unique in its environment (the table
webhook_paths): a path another workflow holds there, in the trash too, is refused, naming that
workflow only to who sees it; a workflow holds a path once. An editor or owner of the workflow saves (W2); the workflow's row is locked while the
newest number is compared, so two saves at once are one after the other."""
from __future__ import annotations

import copy
import dataclasses
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import delete as delete_rows
from sqlalchemy import select
from sqlalchemy import update as update_rows
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, authors, definitions, roles, step_versions, workflows
from .i18n_keys import N_
from .db import savepoint
from .models import User, WebhookPath, Workflow, WorkflowDraft, WorkflowVersion, WorkflowVersionNote, utcnow
from .models.workflows import MAX_VERSION_NOTE, MAX_VERSION_TITLE
from .principals import Viewer
from .projects import NotFound
from .runs import failure_actions
from .text_keys import LINE_BREAKS, one_line_break, without_control_characters

PATH_TAKEN = N_("The workflow “{name}” has this path in this environment already.")
PATH_TAKEN_HIDDEN = N_("Another workflow has this path in this environment already.")
PATH_TWICE = N_("Another webhook step of this workflow has this path.")
TARGETS = ("uat", "production")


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


def _path(value: Any) -> str:
    return value.strip().strip("/").lower() if isinstance(value, str) else ""


PATH_KINDS = {"webhookTrigger": "webhook", "formTrigger": "form",  # a form's path beside a webhook's (plan 29)
              "jiraTrigger": "webhook"}  # Jira calls a webhook's address (plan 70)


def _hooks(definition: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(step id, folded path, kind) of the definition's webhooks and forms with a path."""
    return [(node["id"], _path(node.get("params", {}).get("path")), PATH_KINDS[node.get("type")])
            for node in definition.get("nodes", [])
            if node.get("type") in PATH_KINDS and _path(node.get("params", {}).get("path"))]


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


def _lock_workflow(db: Session, workflow_id: int) -> None:
    """Lock the workflow's row until the transaction ends and read it again: NotFound when it went
    to the trash meanwhile. A plain SELECT ... FOR UPDATE of the row (PostgreSQL refuses FOR UPDATE
    on the outer joins the workflow is loaded with); on SQLite a no-op UPDATE takes the write lock."""
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update_rows(Workflow).where(Workflow.id == workflow_id).values(name=Workflow.name)
                   .execution_options(synchronize_session=False))
    live = db.scalar(select(Workflow.deleted_at.is_(None)).where(Workflow.id == workflow_id).with_for_update())
    if not live:
        raise NotFound()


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


def _end_draft(db: Session, workflow_id: int, user_id: int) -> None:
    """Saved: the saver's draft of the workflow ends (workflow_drafts)."""
    db.execute(delete_rows(WorkflowDraft).where(WorkflowDraft.workflow_id == workflow_id,
                                                WorkflowDraft.user_id == user_id))


def _words(value: Any, longest: int, allowed: frozenset[str] = frozenset()) -> str | None:
    """A version's name or notes as kept: without control characters (security review of 7. 12.: a NUL was a server
    error on PostgreSQL; `allowed`: the notes' line breaks), trimmed, at most `longest` characters, None when empty."""
    text = without_control_characters(one_line_break(str(value or "")), allowed=allowed).strip()[:longest]
    return text or None


def save(db: Session, actor: User, workflow_id: int, *, target: Literal["uat", "production"], base_version: int,
         definition: Any, ip: str | None = None, title: str | None = None, note: str | None = None) -> SaveResult:
    """Save the editor's content to UAT or production (see the module). `title` and `note`: the version's name and
    notes given at the save (the owner, 7. 12.); a save of the same content gives them to the version it stays on
    only when it has none.
    The saver's draft of the workflow ends with it (workflow_drafts)."""
    if target not in TARGETS:
        raise ValueError(f"unknown environment {target!r}")
    definition = step_versions.upgrade(definition)  # steps of an older version kept as they are now (plan 66)
    workflow = workflows.get_visible(db, actor, workflow_id)
    roles.require_workflow(db, actor, workflow, "editor")
    errors, warnings = definitions.check(definition, full=target == "production")
    if errors:
        raise DefinitionRefused(errors)
    _lock_workflow(db, workflow.id)
    newest = _newest(db, workflow.id)
    if newest.number != base_version:
        saver = db.get(User, newest.saved_by) if newest.saved_by is not None else None
        raise Conflict(newest.number, saver.name if saver else None, newest.saved_at)
    # the same content over an author who is gone (turned off or deleted, or an action on failure nobody chose) is
    # the saver's from now on (plan 82: the workflow asked to be saved again): a version of its own, every credential
    # and every action on failure of it chosen anew, by the saver
    takes_over = newest.definition == definition and authors.gone(db, newest)
    definition, refused = failure_actions.hold(db, actor, workflow, definition,
                                               None if takes_over else newest.definition)
    if refused:
        raise DefinitionRefused(refused)
    from .credentials.service import saved_problems  # credentials read the workflows' versions

    same = newest.definition == definition
    refused, cautions = saved_problems(db, actor, definition, {} if takes_over else newest.definition, workflow.id)
    if refused:
        raise DefinitionRefused(refused)
    _hold_paths(db, actor, workflow, target, definition)
    if same and not takes_over:
        chosen, cautions = newest, []  # no new version: its author stays who it was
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
    _end_draft(db, workflow.id, actor.id)
    from .runs import webhook_tokens  # the tokens read the workflows

    webhook_tokens.tidy(db, actor, workflow, newest.saved_at, ip=ip)
    from .runs import form_logins  # a form step's login, as its tokens (review of plan 29, 10)

    form_logins.tidy(db, workflow, newest.saved_at)
    from .runs import pins  # the editor's pins: for trying out, gone at a save (the owner, 11. 12. 2026)

    pins.drop_all(db, actor, workflow.id, ip=ip)
    changed_actions = failure_actions.changes(newest.definition, definition)
    if changed_actions:
        audit.record(db, "workflow.failure_action_set", actor=actor, target_type="workflow", target_id=workflow.id,
                     details=changed_actions, ip=ip)
    return SaveResult(chosen.number, warnings + cautions)


