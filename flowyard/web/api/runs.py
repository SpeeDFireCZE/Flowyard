# SPDX-License-Identifier: AGPL-3.0-or-later
"""/api/v1/workflows/{id}/runs and /api/v1/runs (design of runs, B3, B7): start a run by hand,
the runs of a workflow, one run with its steps, one step's data, one file, and cancel. The reads
take an API key with executions:read; starting and cancelling a session (the runner role)."""
from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import api_keys, principals, step_versions
from ...files import CHUNK
from ...models import Execution, ExecutionStep, User, Workflow, utcnow
from ...principals import Viewer
from ...projects import NotFound
from ...runs import approvals, file_cleaning, run_files, service
from ..base import DB, client_ip, require_principal, require_user, through_key
from . import Body, Nothing, listing, routes, timestamp

router = routes()

Status = Literal["queued", "running", "success", "error", "canceled", "waiting"]
Environment = Literal["uat", "production"]
SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")
# A file is shown in the page only when it is one of these pictures; anything else comes as a file to
# save (design of runs, B12: never HTML or SVG at Flowyard's address).
PREVIEW_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")


class RunStart(Body):
    """definition: the editor's content (left out: the UAT version); start_node_id: the trigger to
    start with, when there are several."""
    definition: dict[str, Any] | None = None
    start_node_id: str | None = None
    stop_at: str | None = None  # run to this step only (plan 19)
    reuse_run: int | None = None  # take from this run the data of the steps that did not change
    stop_before: bool = False  # up to stop_at without it (plan 26); every run to a step is a debug run
    environment: Environment = "uat"  # production: its saved version, while on (plan 28)
    pinned: dict[str, Any] | None = None  # the editor's pins: {step: {output: items}} (plan 30)


def run_json(db: Session, errors: service.Errors, execution: Execution, workflow_name: str) -> dict[str, Any]:
    starter = db.get(User, execution.triggered_by) if execution.triggered_by is not None else None
    # the run whose Run a workflow called it (plan 20), for one who sees it: the link led anybody else nowhere
    caller = None if execution.parent_execution_id is None else db.scalar(
        select(Execution.workflow_id).where(Execution.id == execution.parent_execution_id))
    if caller is not None and not errors.sees(caller):
        caller = None
    return {"id": execution.id, "workflow": {"id": execution.workflow_id, "name": workflow_name},
            "environment": execution.environment, "trigger": execution.trigger_type,
            "start_step": execution.start_node_id, "version": execution.version_number, "status": execution.status,
            "queued_at": timestamp(execution.queued_at), "started_at": timestamp(execution.started_at),
            "finished_at": timestamp(execution.finished_at), "duration_ms": execution.duration_ms,
            "error": errors.text(execution.error_message, execution.error_values), "error_step": execution.error_node_id,
            "cancel_requested": execution.cancel_requested, "stop_at": execution.stop_at,
            "debug": execution.debug, "stop_before": execution.stop_before,  # plan 26
            "parent_run": execution.parent_execution_id if caller is not None else None, "parent_workflow": caller,
            "triggered_by": None if starter is None else {"id": starter.id, "name": starter.name}}


def _called_run(errors: service.Errors, values: Any) -> dict[str, int] | None:
    """The run a failed Run a workflow called (plan 20): its page, for one who sees it."""
    if isinstance(values, dict) and isinstance(values.get("run"), int) and isinstance(values.get("workflow"), int) \
            and errors.sees(values["workflow"]):
        return {"workflow": values["workflow"], "run": values["run"]}
    return None


def step_json(errors: service.Errors, step: ExecutionStep, *, data: bool = False) -> dict[str, Any]:
    error = step.error
    shown: dict[str, Any] = {
        "position": step.position, "node_id": step.node_id, "node_name": step.node_name, "node_type": step.node_type,
        "status": step.status, "reused": step.reused, "times": step.times, "started_at": timestamp(step.started_at),
        "finished_at": timestamp(step.finished_at),
        "duration_ms": step.duration_ms, "input_count": step.input_count, "input_shown": step.input_shown,
        "output_counts": step.output_counts, "outputs_shown": step.outputs_shown,
        "error": None if error is None else {"message": errors.text(error.get("message"), error.get("values")),
                                             "item": error.get("item"), "attempt": error.get("attempt"),
                                             "link": _called_run(errors, error.get("values")),
                                             "line": (error.get("values") or {}).get("line")}}  # Code's (plan 81)
    if data:  # with its data only: the console may be long, the run's list stays light (review of the night)
        told = run_files.states(errors.db, step.input, step.outputs)
        shown.update(input=_told(step.input, told), outputs={name: _told(items, told) for name, items in step.outputs.items()},
                     log=errors.console(step.log) if step.log else None)
    return shown


def _told(items: list[Any], told: dict[str, dict[str, Any]]) -> list[Any]:
    """The items with what is known of their files beside each: when it was last worked with and deleted (plan 90)."""
    return run_files.with_files(items, {ref["id"]: {**ref, **{name: timestamp(at) for name, at in told[ref["id"]].items()}}
                                        for ref in run_files.refs_of(items) if ref["id"] in told}) if told else items


def file_response(request: Request, db: Session, viewer: Viewer, run_id: int, file_id: str, *, inline: bool = False) -> Response:
    """A run's file: an attachment with a safe name, never sniffed nor run as a page; a picture of
    PREVIEW_TYPES inline when asked for."""
    found = service.file(db, viewer, run_id, file_id)
    name, mime, size = found.name, found.mime, found.size
    try:
        handle = request.app.state.files.open(found.execution_id, found.id)
    except FileNotFoundError:  # a database put back without the folder of the files
        raise NotFound() from None
    if not inline:  # a picture a page shows by itself is no work with it
        service.downloaded(db, viewer, found, ip=client_ip(request))
        db.commit()
        file_cleaning.used(request.app.state.database, found.id)

    def chunks():
        with handle:
            while chunk := handle.read(CHUNK):
                yield chunk

    plain = SAFE_NAME.sub("_", name) or "file"
    shown = "inline" if inline and mime in PREVIEW_TYPES else "attachment"
    return StreamingResponse(chunks(), media_type=mime, headers={
        "Content-Disposition": f"{shown}; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}",
        "Content-Length": str(size), "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox", "Cache-Control": "private, no-store"})


@router.post("/workflows/{workflow_id}/runs", status_code=202)
def start_run(request: Request, workflow_id: int, body: RunStart, user: User = Depends(require_user),
              db: Session = DB) -> Any:
    execution = service.start_by_hand(db, user, workflow_id, definition=body.definition,
                                      start_node_id=body.start_node_id, stop_at=body.stop_at,
                                      reuse_run=body.reuse_run, stop_before=body.stop_before,
                                      environment=body.environment, ip=client_ip(request),
                                      box=request.app.state.secret_box, files=request.app.state.files,
                                      pinned=body.pinned)
    db.commit()
    request.app.state.workers.wake()
    return JSONResponse({"id": execution.id, "status": execution.status}, status_code=202)


@router.get("/workflows/{workflow_id}/runs")
def workflow_runs(workflow_id: int, status: Status | None = None, environment: Environment | None = None,
                  trigger: str | None = None, page: int = 1,
                  viewer: Viewer = Depends(require_principal("executions:read")),
                  db: Session = DB) -> dict[str, Any]:
    found = service.list_runs(db, viewer, workflow_id, status=status, environment=environment, trigger=trigger,
                              page=page)
    errors = service.Errors(db, viewer)
    return listing([run_json(db, errors, execution, found.workflow.name) for execution in found.items],
                   total=found.total, page=found.page, pages=found.pages)


def _whole_run(db: Session, viewer: Viewer, execution: Execution, workflow_name: str) -> dict[str, Any]:
    """A run as the editor draws it: with its own flow, its steps without their data, and what it waits for."""
    errors, user_id = service.Errors(db, viewer), principals.user_id_of(viewer)
    return {**run_json(db, errors, execution, workflow_name), "definition": step_versions.upgrade(execution.definition),
            "steps": [step_json(errors, step) for step in service.steps(db, execution.id)],
            "approval": approval_json(db, db.get(User, user_id) if user_id else None, execution)}


@router.get("/workflows/{workflow_id}/editor-run")
def editor_run(workflow_id: int, user: User = Depends(require_user), db: Session = DB) -> Any:
    """The person's newest run of the editor's content (plan 26: the editor finds its debugging again); 204 when
    they have none (a 404 would be an error in the console of every editor opened)."""
    execution = service.editor_run(db, user, workflow_id)
    if execution is None:
        return Response(status_code=204)
    return _whole_run(db, user, execution, db.scalar(select(Workflow.name).where(Workflow.id == workflow_id)) or "")


@router.get("/runs/{run_id}")
def one_run(request: Request, run_id: int, viewer: Viewer = Depends(require_principal("executions:read")),
            db: Session = DB) -> dict[str, Any]:
    """A run; its flow only for who may read workflows too (a key with the area Runs alone may not)."""
    execution, workflow = service.get_run(db, viewer, run_id)
    found = _whole_run(db, viewer, execution, workflow.name)
    if through_key(request) and not api_keys.grants(api_keys.scopes_of(request.state.api_key), "workflows:read"):
        del found["definition"]
    return found


@router.get("/runs/{run_id}/steps/{node_id}")
def run_step(run_id: int, node_id: str, viewer: Viewer = Depends(require_principal("executions:read")),
             db: Session = DB) -> dict[str, Any]:
    return step_json(service.Errors(db, viewer), service.step_data(db, viewer, run_id, node_id), data=True)


@router.get("/runs/{run_id}/files/{file_id}")
def run_file(request: Request, run_id: int, file_id: str, viewer: Viewer = Depends(require_principal("executions:read")),
             db: Session = DB) -> Response:
    return file_response(request, db, viewer, run_id, file_id)


@router.post("/runs/{run_id}/cancel")
def cancel_run(request: Request, run_id: int, body: Nothing, user: User = Depends(require_user),
               db: Session = DB) -> dict[str, Any]:
    execution = service.cancel(db, user, run_id, ip=client_ip(request))
    db.commit()
    _execution, workflow = service.get_run(db, user, run_id)
    return run_json(db, service.Errors(db, user), execution, workflow.name)


def _own_test(execution: Execution, user: User | None) -> bool:
    """A run of the editor's content that `user` started (plan 35)."""
    return user is not None and execution.version_number is None and execution.triggered_by == user.id


def _takes_comment(user: User | None, execution: Execution, waiting: Any) -> bool:
    """Whether the reader's answer in place may carry a comment: always at one's own test."""
    return waiting.comment_on or _own_test(execution, user)


def _may_answer(db: Session, user: User | None, execution: Execution, waiting: Any) -> bool:
    """The editor's runner of its content, or a person chosen for a signed-in request (plan 35)."""
    from ..approval_pages import may_answer

    return _own_test(execution, user) or (waiting.mode == "signed_in" and may_answer(db, waiting, user))


def waiting_step(execution: Execution, waiting: Any) -> str:
    """The name of the step a run waits at (plan 35), as its definition names it; else the step's id."""
    return next((node.get("name") for node in execution.definition.get("nodes", []) if node.get("id") == waiting.node_id),
                waiting.node_id)


def approval_json(db: Session, user: User | None, execution: Execution) -> dict[str, Any] | None:
    """Where a waiting run waits and whether the reader may answer in place (plan 35); None for any other run."""
    waiting = approvals.waiting_of(db, execution.id) if execution.status == "waiting" else None
    if waiting is None:
        return None
    step = waiting_step(execution, waiting)
    if waiting.kind == "form":  # a form a run waits for is filled through its link only (plan 49)
        return {"step": step, "kind": "form", "may_answer": False, "comment_on": False}
    return {"step": step, "kind": "approval", "may_answer": _may_answer(db, user, execution, waiting),
            "comment_on": _takes_comment(user, execution, waiting)}


class ApprovalAnswer(Body):
    """An answer to the request a run waits for (plan 35): approved or rejected, with an optional comment."""
    answer: Literal["approved", "rejected"]
    comment: str | None = None


@router.post("/runs/{run_id}/approval")
def answer_approval(request: Request, run_id: int, body: ApprovalAnswer, user: User = Depends(require_user),
                    db: Session = DB) -> Any:
    """The editor answers in place (spec of Approval, 4): the person who ran the editor's content, or a person chosen
    for a signed-in request; anyone else answers through the link. 409 when the run waits for nothing any more."""
    from ..approval_pages import MAX_COMMENT, record

    execution, _workflow = service.get_run(db, user, run_id)
    waiting = approvals.waiting_of(db, execution.id)
    if waiting is None or waiting.kind == "form":  # a form is filled through its link (plan 49)
        return JSONResponse({"error": "not_waiting"}, status_code=409)
    if not _may_answer(db, user, execution, waiting):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    comment = approvals.comment_of(body.comment) if _takes_comment(user, execution, waiting) else ""
    if len(comment) > MAX_COMMENT:
        return JSONResponse({"error": "comment_too_long"}, status_code=422)
    if not approvals.answer(db, waiting.id, answer=body.answer, by=user.name, comment=comment or None, now=utcnow()):
        return JSONResponse({"error": "not_waiting"}, status_code=409)
    record(db, waiting, body.answer, actor=user, ip=client_ip(request))
    db.commit()
    request.app.state.workers.wake()
    return {"answered": body.answer}
