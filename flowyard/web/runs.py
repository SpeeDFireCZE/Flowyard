# SPDX-License-Identifier: AGPL-3.0-or-later
"""The runs on a workflow's page and a run's address (design of runs, B7, B12; plan 16).

The workflow's page lists its runs for a browser without JavaScript (templates/_runs.html: the newest
first, filters, pages); its head has Run for a runner and up (the UAT version) and Runs, the editor's
tab Runs (plan 17). /workflows/{id}/runs/{run} is the editor's page on its tab Runs with that run (the
editor draws it and its steps' data); for a browser without JavaScript, or an editor not built, the
page carries the run's breakdown (_run_body.html): its heading with Refresh, Cancel while it waits
or runs, and each step in the order it ran with what came in and went out (the items that were kept,
with the counts) and its files: Download, and a preview of a picture."""
from __future__ import annotations

import json
import time
from datetime import UTC
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import i18n, instance_settings, nodes, roles
from ..i18n_keys import N_
from ..models import Execution, ExecutionStep, User, Workflow
from ..projects import Invalid, NotFound
from ..runs import approvals, run_files, service
from . import editor
from .api.runs import PREVIEW_TYPES, file_response, waiting_step
from .base import DB, client_ip, render, require_csrf, require_user
from .forms import problems_of
from .overview import number, relative_time

router = APIRouter()

STATUS_LABELS = {"queued": N_("Waits for a free place"), "running": N_("Running"), "success": N_("Succeeded"),
                 "error": N_("Failed"), "canceled": N_("Stopped"), "waiting": N_("Waits for an answer")}
STATUS_KINDS = {"queued": "info", "running": "info", "success": "ok", "error": "danger", "canceled": "warn",
                "waiting": "info"}
STEP_LABELS = {"success": N_("Done"), "error": N_("Failed"), "skipped": N_("Skipped")}
ENVIRONMENT_LABELS = {"uat": N_("UAT"), "production": N_("Production")}
LIVE = ("queued", "running")
CANCELABLE = (*LIVE, "waiting")  # a run waiting for an approval (plan 35) is stopped too, but not watched live
RUN_WHEN = N_("Run {when}")


def duration(milliseconds: int | None, *, whole: bool = False) -> str:
    """`whole`: in seconds alone, of what still goes on."""
    if milliseconds is None:
        return ""
    if milliseconds < 1000:
        return i18n.translate_with(N_("{ms} ms"), None, ms=milliseconds)
    seconds = milliseconds / 1000
    if seconds < 60:
        return i18n.translate_with(N_("{seconds} s"), None, seconds=int(seconds) if whole else i18n.decimal(seconds))
    return i18n.translate_with(N_("{minutes} min {seconds} s"), None, minutes=int(seconds // 60),
                               seconds=int(seconds % 60))


def trigger_label(trigger_type: str) -> str:
    step = nodes.REGISTRY.get(trigger_type)
    return i18n.translate(step.label) if step else trigger_type


def moment_text(moment: Any, zone: Any) -> str:
    """A run's date and time as the editor writes it (history.js momentText: the reader's language, to
    the second), in the instance's time zone."""
    local = moment.astimezone(zone)
    if i18n.current_language() == "cs":
        return f"{local.day}. {local.month}. {local.year} {local:%H:%M:%S}"
    return f"{local:%m/%d/%Y, %I:%M:%S %p}"


def run_row(errors: service.Errors, execution: Execution, workflow_id: int, starter: str | None = None, *,
            zone: Any = UTC) -> dict[str, Any]:
    """A run as a row of the list and the head of its page, named by the date and time it started
    (the owner asked for its date and time, not its number); `starter`: who started it by hand."""
    return {"id": execution.id, "href": f"/workflows/{workflow_id}/runs/{execution.id}",
            "title": i18n.translate_with(RUN_WHEN, None,
                                         when=moment_text(execution.started_at or execution.queued_at, zone)),
            "status": execution.status, "status_text": i18n.translate(STATUS_LABELS[execution.status]),
            "status_kind": STATUS_KINDS[execution.status], "live": execution.status in LIVE,
            "cancelable": execution.status in CANCELABLE,
            "environment": i18n.translate(ENVIRONMENT_LABELS.get(execution.environment, execution.environment)),
            "trigger": trigger_label(execution.trigger_type) + (f", {starter}" if starter else ""),
            "version": (i18n.translate_with(N_("Version {number}"), None, number=execution.version_number)
                        if execution.version_number is not None else i18n.translate(N_("The editor's content"))),
            "queued": relative_time(execution.queued_at, zone), "duration": duration(execution.duration_ms),
            "error": errors.text(execution.error_message, execution.error_values)}


def runs_context(request: Request, db: Session, viewer: User, workflow: Workflow) -> dict[str, Any]:
    """The list of runs of the workflow's page: ?runs_status=, ?runs_environment=, ?runs_page=."""
    params = request.query_params
    status = params.get("runs_status") if params.get("runs_status") in STATUS_LABELS else None
    environment = params.get("runs_environment") if params.get("runs_environment") in ENVIRONMENT_LABELS else None
    found = service.list_runs(db, viewer, workflow.id, status=status, environment=environment,
                              page=number(params.get("runs_page")) or 1)
    starters = {user.id: user.name for user in db.scalars(select(User).where(
        User.id.in_({execution.triggered_by for execution in found.items if execution.triggered_by})))}
    base = f"/workflows/{workflow.id}?" + "".join(
        f"{name}={value}&" for name, value in (("runs_status", status), ("runs_environment", environment)) if value)
    zone, errors = instance_settings.time_zone(db), service.Errors(db, viewer)
    return {"rows": [run_row(errors, execution, workflow.id, starters.get(execution.triggered_by), zone=zone)
                     for execution in found.items],
            "page": found.page, "pages": found.pages, "status": status or "", "environment": environment or "",
            "again": f"{base}at={time.time_ns()}#runs",  # another address each time, or a browser only goes to the place in it
            "previous": f"{base}runs_page={found.page - 1}#runs" if found.page > 1 else None,
            "next": f"{base}runs_page={found.page + 1}#runs" if found.page < found.pages else None,
            "statuses": [(key, i18n.translate(label)) for key, label in STATUS_LABELS.items()],
            "environments": [(key, i18n.translate(label)) for key, label in ENVIRONMENT_LABELS.items()],
            "may_run": roles.at_least(roles.workflow_role(db, viewer, workflow), "runner")}


def _pretty(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _items(items: list[Any], base: str, told: dict[str, dict[str, Any]], zone: Any) -> list[dict[str, Any]]:
    """`told`: when each file was last worked with and when it was deleted (run_files.states)."""
    def file(name: str, ref: dict[str, Any]) -> dict[str, Any]:
        about, href = told.get(str(ref.get("id")), {}), f"{base}/files/{ref.get('id')}"
        used, deleted = (relative_time(about[key], zone) if about.get(key) else None for key in ("last_used_at", "deleted_at"))
        return {"name": name, "file": ref.get("name"), "mime": ref.get("mime"), "size": ref.get("size"), "used": used, "deleted": deleted,
                "href": href, "preview": f"{href}?inline=1" if ref.get("mime") in PREVIEW_TYPES and not deleted else None}

    return [{"data": _pretty(item.get("json", {})),
             "files": [file(name, ref) for name, ref in (item.get("binary") or {}).items() if isinstance(ref, dict)]} for item in items]


def _cut(shown: int, count: int) -> str | None:
    if shown >= count:
        return None
    return i18n.translate_with(N_("{shown} of {count} shown"), None, shown=shown, count=count)


def step_view(errors: service.Errors, step: ExecutionStep, base: str, *, with_data: bool) -> dict[str, Any]:
    """A step of the run's page; its data only when `with_data` (review of plan 12, I3: every step's
    data made a page of megabytes, fetched again every 2 s while the run went on)."""
    error, zone = step.error, instance_settings.time_zone(errors.db)
    told = run_files.states(errors.db, step.input, step.outputs) if with_data else {}
    return {
        "node_id": step.node_id, "name": step.node_name, "type": trigger_label(step.node_type),
        "with_data": with_data, "href": f"{base}?step={quote(step.node_id, safe='')}#step-{step.node_id}",
        "output_total": sum(step.output_counts.values()),
        "status": step.status, "status_text": i18n.translate(STEP_LABELS.get(step.status, step.status)),
        "status_kind": {"success": "ok", "error": "danger"}.get(step.status, "neutral"),
        "duration": duration(step.duration_ms), "input": _items(step.input, base, told, zone) if with_data else [],
        "log": errors.console(step.log) if with_data else [],  # plan 39
        "input_count": step.input_count, "input_cut": _cut(step.input_shown, step.input_count),
        "outputs": [{"name": name, "entries": _items(step.outputs.get(name, []), base, told, zone) if with_data else [],
                     "count": count, "cut": _cut(step.outputs_shown.get(name, 0), count)}
                    for name, count in step.output_counts.items()],
        "error": None if error is None else {
            "message": errors.text(error.get("message"), error.get("values")),
            "item": None if error.get("item") is None else error["item"] + 1, "attempt": error.get("attempt")}}


def _visible_run(db: Session, user: User, workflow_id: int, run_id: int) -> tuple[Execution, Workflow]:
    execution, workflow = service.get_run(db, user, run_id)
    if workflow.id != workflow_id:
        raise NotFound()
    return execution, workflow


def _waiting_at(db: Session, execution: Execution) -> str | None:
    """The name of the step a waiting run waits at (plan 35), or None."""
    waiting = approvals.waiting_of(db, execution.id) if execution.status == "waiting" else None
    return waiting_step(execution, waiting) if waiting is not None else None


@router.get("/workflows/{workflow_id}/runs/{run_id}")
def run_page(request: Request, workflow_id: int, run_id: int, user: User = Depends(require_user),
             db: Session = DB) -> Response:
    """A run's address is the editor on its tab Runs with this run (plan 16, Task 5); without
    JavaScript, or without a built editor, the breakdown of the run (with the data of one step: the
    one asked for by ?step=, else the one that failed)."""
    execution, workflow = _visible_run(db, user, workflow_id, run_id)
    errors = service.Errors(db, user)
    base = f"/workflows/{workflow.id}/runs/{execution.id}"
    chosen = request.query_params.get("step") or execution.error_node_id
    breakdown = {"run": run_row(errors, execution, workflow.id, zone=instance_settings.time_zone(db)),
                 "steps": [step_view(errors, step, base, with_data=step.node_id == chosen)
                           for step in service.steps(db, execution.id)],
                 "triggered_by": db.get(User, execution.triggered_by) if execution.triggered_by else None,
                 "waiting_at": _waiting_at(db, execution), "here": base}
    return render(request, "editor.html", {**editor.editor_context(db, user, workflow), **breakdown})


@router.post("/workflows/{workflow_id}/runs", dependencies=[Depends(require_csrf)])
def start_run(request: Request, workflow_id: int, environment: str = Form("uat"), user: User = Depends(require_user),
              db: Session = DB) -> Response:
    from .workflows import workflow_page  # the page of the workflow answers a refusal

    try:  # UAT or production, as Run's menu chose (plan 28)
        execution = service.start_by_hand(db, user, workflow_id, ip=client_ip(request),
                                          environment="production" if environment == "production" else "uat",
                                          box=request.app.state.secret_box, files=request.app.state.files)
    except Invalid as refused:
        db.rollback()
        return workflow_page(request, db, user, workflow_id, problems=problems_of(refused), status_code=422)
    db.commit()
    request.app.state.workers.wake()
    return RedirectResponse(f"/workflows/{workflow_id}/runs/{execution.id}?saved=run_started", status_code=303)


@router.post("/workflows/{workflow_id}/runs/{run_id}/cancel", dependencies=[Depends(require_csrf)])
def cancel_run(request: Request, workflow_id: int, run_id: int, user: User = Depends(require_user),
               db: Session = DB) -> Response:
    _visible_run(db, user, workflow_id, run_id)
    try:
        said = stop_said(service.cancel(db, user, run_id, ip=client_ip(request)))
    except Invalid:
        return RedirectResponse(f"/workflows/{workflow_id}/runs/{run_id}?saved=run_ended", status_code=303)
    db.commit()
    return RedirectResponse(f"/workflows/{workflow_id}/runs/{run_id}?saved={said}", status_code=303)


def stop_said(stopped: Execution) -> str:
    """The message behind a stop (web/forms.py): one that runs is only asked, and ends at its next step."""
    return "run_canceled" if stopped.status == "canceled" else "run_stopping"


@router.get("/workflows/{workflow_id}/runs/{run_id}/files/{file_id}")
def run_file(request: Request, workflow_id: int, run_id: int, file_id: str, inline: str = "",
             user: User = Depends(require_user), db: Session = DB) -> Response:
    _visible_run(db, user, workflow_id, run_id)
    return file_response(request, db, user, run_id, file_id, inline=inline == "1")
