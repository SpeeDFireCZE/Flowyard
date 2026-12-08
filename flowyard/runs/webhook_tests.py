# SPDX-License-Identifier: AGPL-3.0-or-later
"""The test address of a webhook (spec 2026-11-29-flowyard-webhook-addresses-design.md; plan 18).

One who may run the workflow (a runner and up, as Run in the editor) listens with the editor's
content: for LISTEN_SECONDS the next call of /webhook-test/{path} with the Webhook step's method runs
that content from the step, once, as a run of the editor's content in UAT (version none, started by
the listener). A workflow listens on one path at a time (a new Listen replaces its own), and no two
workflows listen on one path. web/webhooks.py answers the call; upkeep clears the old rows."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import definitions, roles, step_versions, workflows
from ..db import savepoint
from ..i18n_keys import N_
from ..models import User, WebhookPath, WebhookTest, Workflow, utcnow
from ..projects import NotFound
from ..projects import FieldProblem, Invalid
from .service import UAT_FIRST, check_stop_at, check_stop_before

LISTEN_SECONDS = 120
KEEP = timedelta(days=1)  # a row that ran is kept this long (the editor reads its run)
NOT_A_HOOK = N_("Listening needs a Webhook step with a path.")
# A Form start listens as a Webhook does (plan 29): its test address /form-test/{path}, a send of the form (POST)
KINDS = {"webhookTrigger": "webhook", "formTrigger": "form"}
OTHER_LISTENS = N_("Another workflow listens on this path now.")
PATH_OF_ANOTHER = N_("Another workflow, which you may not edit, uses this path. Choose another path.")


def _path(value: Any) -> str:
    return value.strip().strip("/").lower() if isinstance(value, str) else ""


def _held_by_another(db: Session, actor: User, workflow_id: int, path: str, kind: str) -> bool:
    """Whether a workflow the actor may not edit has the path saved (audit of 5. 12., access M1: a test took the
    calls meant for another team's test address, and kept its owner from listening)."""
    holders = set(db.scalars(select(WebhookPath.workflow_id).where(WebhookPath.path == path, WebhookPath.kind == kind,
                                                                   WebhookPath.workflow_id != workflow_id)))
    for holder in holders:
        try:
            roles.require_workflow(db, actor, workflows.get_visible(db, actor, holder), "editor")
        except (NotFound, roles.Forbidden):
            return True
    return False


def listen(db: Session, actor: User, workflow_id: int, *, node_id: Any, definition: Any,
           stop_at: str | None = None, stop_before: bool = False) -> WebhookTest:
    """Listen for one call of the test address of the Webhook step `node_id` of `definition`; the call
    runs to the step `stop_at` only, when given (plan 19)."""
    definition = step_versions.upgrade(definition)  # an editor of before (plan 66)
    workflow = workflows.get_visible(db, actor, workflow_id)
    role = roles.require_workflow(db, actor, workflow, "runner")
    version_number = None
    if not roles.at_least(role, "editor"):  # one who may not edit listens with the UAT version (plan 21)
        if workflow.uat_version is None:
            raise Invalid([FieldProblem(None, UAT_FIRST)])
        definition, version_number = workflow.uat_version.definition, workflow.uat_version.number
    errors, _warnings = definitions.check(definition, full=False)
    if errors:
        raise Invalid([FieldProblem(f"definition.{problem.node_id}" if problem.node_id else "definition",
                                    problem.message, problem.values) for problem in errors])
    hook = next((node for node in definition["nodes"] if node.get("id") == node_id
                 and node.get("type") in KINDS), None)
    kind = KINDS[hook["type"]] if hook is not None else "webhook"
    path = _path((hook or {}).get("params", {}).get("path"))
    if hook is None or not path:
        raise Invalid([FieldProblem("node_id", NOT_A_HOOK)])
    check_stop_before(node_id, stop_at, stop_before)  # up to it without it (plan 26)
    check_stop_at(definition, node_id, stop_at)
    if _held_by_another(db, actor, workflow.id, path, kind):
        raise Invalid([FieldProblem("node_id", PATH_OF_ANOTHER)])
    now = utcnow()
    if _listening_elsewhere(db, workflow.id, path, now, kind):
        raise Invalid([FieldProblem("node_id", OTHER_LISTENS)])
    # The path is one row's (a unique constraint): another workflow's row that no longer listens goes,
    # and so does this workflow's own.
    db.execute(delete(WebhookTest).where(WebhookTest.path == path, WebhookTest.kind == kind,
                                         WebhookTest.workflow_id != workflow.id,
                                         or_(WebhookTest.execution_id.is_not(None), WebhookTest.expires_at <= now)))
    db.execute(delete(WebhookTest).where(WebhookTest.workflow_id == workflow.id))
    row = WebhookTest(workflow_id=workflow.id, node_id=node_id, path=path, kind=kind,
                      method=str(hook.get("params", {}).get("method") or "POST").upper() if kind == "webhook" else "POST",
                      definition=definition,
                      user_id=actor.id, expires_at=now + timedelta(seconds=LISTEN_SECONDS), stop_at=stop_at,
                      stop_before=bool(stop_at is not None and stop_before),
                      version_number=version_number)
    try:
        with savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError:  # another Listen came meanwhile (review of plan 18, M4)
        mine = db.scalar(select(WebhookTest).where(WebhookTest.workflow_id == workflow.id))
        if mine is not None and (mine.kind, mine.path) == (kind, path):  # one's own second click: it listens
            return mine
        raise Invalid([FieldProblem("node_id", OTHER_LISTENS)]) from None
    return row


def _listening_elsewhere(db: Session, workflow_id: int, path: str, now: datetime, kind: str = "webhook") -> bool:
    return db.scalar(select(WebhookTest.id).where(WebhookTest.path == path, WebhookTest.kind == kind,
                                                  WebhookTest.workflow_id != workflow_id,
                                                  WebhookTest.execution_id.is_(None), WebhookTest.expires_at > now)) \
        is not None


def state(db: Session, viewer: Any, workflow_id: int) -> dict[str, Any]:
    """Whether the workflow listens, until when, and the run a call started (the editor shows it)."""
    workflow = workflows.get_visible(db, viewer, workflow_id)
    row = db.scalar(select(WebhookTest).where(WebhookTest.workflow_id == workflow.id))
    if row is None:
        return {"listening": False, "expires_at": None, "execution_id": None}
    # the run a call started is its listener's: another's editor never follows it (review of plan 26, M2)
    return {"listening": row.execution_id is None and row.expires_at > utcnow(),
            "expires_at": row.expires_at.isoformat(),
            "execution_id": row.execution_id if row.user_id == getattr(viewer, "id", None) else None}


def stop(db: Session, actor: User, workflow_id: int) -> None:
    workflow = workflows.get_visible(db, actor, workflow_id)
    roles.require_workflow(db, actor, workflow, "runner")
    db.execute(delete(WebhookTest).where(WebhookTest.workflow_id == workflow.id))


def take(db: Session, path: str, method: str, kind: str = "webhook") -> WebhookTest | str | None:
    """The listener a call of the test address answers to, locked for this transaction: "method" when
    only its method differs; None when nobody listens (or the listener may no longer run the flow)."""
    now = utcnow()
    live = (WebhookTest.path == path, WebhookTest.kind == kind, WebhookTest.execution_id.is_(None),
            WebhookTest.expires_at > now)
    found = db.scalar(select(WebhookTest.id).where(*live))  # read first: a call that finds nobody locks nothing (M5)
    if found is None:
        return None
    _lock(db, found)
    row = db.scalar(select(WebhookTest).where(WebhookTest.id == found, *live).with_for_update())
    if row is None:
        return None
    if row.method != method:
        return "method"
    listener = db.get(User, row.user_id) if row.user_id is not None else None
    workflow = db.get(Workflow, row.workflow_id)
    if listener is None or listener.disabled or workflow is None or workflow.deleted_at is not None \
            or not roles.at_least(roles.workflow_role(db, listener, workflow), "runner"):
        return None
    return row


def _lock(db: Session, row_id: int) -> None:
    """SQLite's write lock (as runs.start._hold); PostgreSQL's row lock is the FOR UPDATE after it."""
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(WebhookTest).where(WebhookTest.id == row_id).values(id=WebhookTest.id)
                   .execution_options(synchronize_session=False))


def clear_expired(db: Session, now: datetime) -> int:
    """Delete the rows nobody called before they expired and those that ran a day ago; how many."""
    return db.execute(delete(WebhookTest).where(or_(
        (WebhookTest.execution_id.is_(None)) & (WebhookTest.expires_at <= now),
        WebhookTest.created_at <= now - KEEP)).execution_options(synchronize_session=False)).rowcount


def listening(db: Session, path: str, kind: str) -> WebhookTest | None:
    """The listener of a path, read only (a form's page shown while somebody listens; plan 29); take() decides."""
    return db.scalar(select(WebhookTest).where(WebhookTest.path == path, WebhookTest.kind == kind,
                                               WebhookTest.execution_id.is_(None), WebhookTest.expires_at > utcnow()))

