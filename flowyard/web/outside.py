# SPDX-License-Identifier: AGPL-3.0-or-later
"""What answers at an address from outside, a webhook's or a form's, and the run a call or a send of it queues: the
version of the workflow that holds the path in production or in UAT while that environment is on, at the test address
the content somebody listens with (runs/webhook_tests.py)."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import authors, instance_settings, maintenance
from ..credentials import runtime
from ..engine import StepFailed
from ..files import free_name
from ..models import WebhookPath, WebhookTest, Workflow, utcnow
from ..models.workflows import PATH_KINDS
from ..runs import webhook_tests
from ..runs.start import WorkflowGone, queue_run
from ..text_keys import folded_path
from .call_bodies import File

# Why nothing answers at an address, said in the log (plan 75)
NO_PATH = "no workflow holds this path"
TRASH = "its workflow is in the trash"
OFF = "its environment is off"
NOT_LISTENING = "nobody listens on it"
METHOD = "another method than its step's"
PATIENCE = 2.0  # seconds a call waits for a vault somebody else's call asks already: a stranger holds no thread for long


class CredentialUnread(Exception):
    """The credential the step proves its callers by cannot be read now: why, in words without a secret."""


class Moving(Exception):
    """The database began to move while the call came in (plan 48): a run queued now would stay in the one left."""


def _which(row: WebhookTest) -> tuple[int, datetime]:
    """Which listener it is: by its time too, for SQLite gives a new row the id of the one it replaces."""
    return row.id, row.created_at


def _listener(db: Session, kind: str, path: str, method: str) -> dict[str, Any] | str:
    """The listener of the test address: its editor's content and step."""
    row = webhook_tests.listening(db, path, kind)
    if row is None:
        return NOT_LISTENING
    if row.method != method:
        return METHOD
    return {"workflow_id": row.workflow_id, "definition": row.definition, "number": row.version_number,
            "node_id": row.node_id, "test": _which(row), "stop_at": row.stop_at, "stop_before": row.stop_before,
            "saved_by": row.user_id}  # whose rights read the caller's credential (plan 40)


def _deployed(db: Session, environment: str, kind: str, path: str) -> dict[str, Any] | str:
    held = db.scalar(select(WebhookPath).where(WebhookPath.environment == environment, WebhookPath.kind == kind,
                                               WebhookPath.path == path))
    workflow = db.get(Workflow, held.workflow_id) if held else None
    if workflow is None:
        return NO_PATH
    if workflow.deleted_at is not None:
        return TRASH
    on, version = (workflow.production_active, workflow.production_version) if environment == "production" \
        else (workflow.uat_active, workflow.uat_version)
    if not on or version is None:
        return OFF
    return {"workflow_id": workflow.id, "definition": version.definition, "number": version.number,
            "node_id": held.node_id, "saved_by": version.saved_by}


def find(database: Any, environment: str, kind: str, path: str, method: str = "POST") -> dict[str, Any] | str:
    """The workflow, the version and the step that answer at the address; else why nothing does."""
    path = folded_path(path)
    with database.session() as db:
        found = _listener(db, kind, path, method) if environment == "test" else _deployed(db, environment, kind, path)
        if isinstance(found, str):
            return found
        hook = next((node for node in found["definition"].get("nodes", [])
                     if node.get("id") == found["node_id"] and PATH_KINDS.get(node.get("type")) == kind), None)
        if hook is None:
            return NO_PATH
        if kind == "webhook" and str((hook.get("params") or {}).get("method") or "POST").upper() != method:
            return METHOD
        return {**found, "hook": hook, "kind": kind, "path": path, "environment": environment,
                "file_max": instance_settings.file_max_bytes(db),
                "files_max": instance_settings.run_files_max_bytes(db)}


def credential_values(request: Request, found: dict[str, Any], chosen: Any) -> Any:
    """The values of the credential `chosen` (the one the caller proves itself with, or a form's Turnstile key; plans
    40, 44), read with the rights of who saved the version (or started the test listener), as a run would;
    CredentialUnread when they cannot be read now."""
    try:
        with request.app.state.database.session() as db:
            # a test listener's own rights; else the version's author, also turned off or deleted since (plan 82)
            number = None if "test" in found else found["number"]
            person = authors.of_kept(db, found["workflow_id"], number, found["saved_by"])
            read = runtime.reader(db, request.app.state.secret_box, person,
                                  "production" if found["environment"] == "production" else "uat", chosen,
                                  found["workflow_id"], for_run=True, patience=PATIENCE)
        return read()
    except StepFailed as failed:
        raise CredentialUnread(failed.words()) from None


def _take_listener(db: Session, found: dict[str, Any]) -> tuple[WebhookTest, dict[str, Any]]:
    """The listener of the test address that was called, read again and locked (one call runs it once), and what queue_run() takes from it
    for the run of the call; WorkflowGone when it listens no more."""
    row = webhook_tests.take(db, found["path"], found["kind"])
    if row is None or _which(row) != found["test"]:
        raise WorkflowGone()
    is_debug = row.stop_at is not None or bool(row.reused)  # run to a step (plan 26), or beside pinned data (plan 30)
    return row, {"triggered_by": row.user_id, "stop_at": row.stop_at, "stop_before": row.stop_before, "reused": row.reused, "debug": is_debug}


def queue(request: Request, found: dict[str, Any], item: dict[str, Any], files: list[File],
          also: Callable[[Session, int], None] | None = None) -> int:
    """The run of the call with its files and what `also` keeps beside it, in one transaction: a refusal leaves no run
    behind, and no file (removed while the transaction still holds the run's id)."""
    store = request.app.state.files
    with request.app.state.database.session() as db:
        if maintenance.on():
            raise Moving()
        workflow, row = db.get(Workflow, found["workflow_id"]), None
        if "test" in found:
            row, more = _take_listener(db, found)
        else:
            more = {"while_on": True, "triggered_by": found.get("triggered_by")}  # a form's user (plan 29)
        execution = queue_run(db, workflow, environment="production" if found["environment"] == "production" else "uat",
                              start_node=found["hook"], definition=found["definition"],
                              version_number=found["number"], items=[item], **more)
        if row is not None:
            row.execution_id, row.expires_at = execution.id, utcnow()  # spent for good, whatever becomes of its run
            row.reused = None  # the run has the pinned data now
        left, binary, sent = found["files_max"], {}, {one[0] for one in files}
        try:
            for name, file_name, kind, readable in files:
                ref = store.put(db, readable, execution_id=execution.id, name=file_name, mime=kind,
                                max_bytes=found["file_max"], run_left=left)
                left -= ref.size
                # a second file under a name gets one of its own, that no other field of the call has
                binary[free_name(name, sent) if name in binary else name] = ref.to_json()
                sent |= set(binary)
            if binary:
                execution.start_items = [{**execution.start_items[0], "binary": binary}]
            if also is not None:
                also(db, execution.id)
            db.flush()
        except BaseException:
            store.forget(execution.id)
            raise
        return execution.id
