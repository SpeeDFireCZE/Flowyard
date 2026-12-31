# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Runs (design of runs, B9), for the admins of the instance: how much of a step's data a
run keeps, how long a run may take, the caps of files, how long and how many runs are kept, the
internal hosts HTTP Request may call, and how much room the files of runs take."""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import db_pool, instance_settings, projects
from ...i18n import translate, translate_with
from ...i18n_keys import N_
from ...models import User
from ...projects import FieldProblem, Invalid
from ...runs import going, stuck
from ...whole_numbers import whole
from ..base import DB, client_ip, posted_texts, render, require_csrf, require_instance_admin
from ..forms import problems_of
from ..runs import ENVIRONMENT_LABELS, RUN_WHEN, STATUS_KINDS, STATUS_LABELS, duration, moment_text, stop_said, trigger_label
from . import page

router = APIRouter()
STOPPING = N_("Stopping…")
AFTER_STEP = N_("after “{step}”")


@page.section("runs")
def runs_context(request: Request, db: Session, user: User) -> dict[str, Any]:
    values = {key.removeprefix("runs."): str(instance_settings.run_limit(db, key)) for key in instance_settings.RUN_LIMITS}
    runners = request.app.state.workers
    if runners.fixed:  # FLOWYARD_WORKERS says (plan 75): shown as it is, not changed here
        values["workers"] = str(runners.count)
    ranges = {key.removeprefix("runs."): limits[1:] for key, limits in instance_settings.RUN_LIMITS.items()}
    return {"run_settings": {"now": _now(request, db, user), "current": values, "ranges": ranges,
                             "workers_fixed": runners.fixed, "sqlite": request.app.state.database.backend == "sqlite",
                             "hosts": "\n".join(instance_settings.http_allowed_hosts(db)),
                             "used": page.size_text(request.app.state.files.used_bytes(db))}}


def _now(request: Request, db: Session, viewer: User) -> dict[str, Any]:
    """The card Running now (plan 97)."""
    runners, zone = request.app.state.workers, instance_settings.time_zone(db)
    now = going.on(db, held=lambda run_id: stuck.at(runners, run_id))
    return {"running": now.running, "queued": now.queued, "places": runners.count, "behind": runners.behind.count(),
            "more": max(0, now.running + now.queued - len(now.rows)),  # one may be queued between the count and the list
            "rows": [_row(one, viewer, zone) for one in now.rows], "at": time.time_ns()}


def _row(one: going.Going, viewer: User, zone: Any) -> dict[str, Any]:
    if one.is_asked and one.status == "running":
        status, kind = STOPPING, "warn"
    else:
        status, kind = STATUS_LABELS[one.status], STATUS_KINDS[one.status]
    step = one.step or ""
    if one.is_after:
        step = translate_with(AFTER_STEP, None, step=step)
    elif one.step_seconds is not None and one.seconds - one.step_seconds > 5:  # else it says nothing more
        step = f"{step} ({duration(one.step_seconds * 1000, whole=True)})"
    return {"id": one.id, "href": None if one.is_trashed else f"/workflows/{one.workflow_id}/runs/{one.id}", "workflow": one.workflow,
            "project": projects.label(one.project, viewer),
            "environment": translate(ENVIRONMENT_LABELS.get(one.environment, one.environment)),
            "status_text": translate(status), "status_kind": kind, "is_asked": one.is_asked,
            "title": translate_with(RUN_WHEN, None, when=moment_text(one.begun, zone)),
            "step": step, "duration": duration(max(1, one.seconds) * 1000, whole=True),
            "trigger": trigger_label(one.trigger_type) + (f", {one.starter}" if one.starter else "")}


@router.get("/settings/runs/now")
def running_now(request: Request, user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    """The inside of the card: the page asks for it again while it is open (static/js/runs-now.js)."""
    return render(request, "settings/_runs_now.html", {"now": _now(request, db, user)})


@router.post("/settings/runs/{run_id}/stop")
def stop_run(request: Request, run_id: int, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
             db: Session = DB) -> Response:
    try:
        said = stop_said(going.stop(db, user, run_id, ip=client_ip(request)))
    except Invalid:  # it had ended
        return page.back("runs", "run_ended", "running-now")
    db.commit()
    return page.back("runs", said, "running-now")


@router.post("/settings/runs")
def save_runs(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
              db: Session = DB, typed: dict[str, str] = Depends(posted_texts)) -> Response:
    runners = request.app.state.workers
    if runners.fixed:  # the variable's (plan 75): the stored one stays
        typed["workers"] = str(instance_settings.run_workers(db))
    try:
        if not runners.fixed:  # a server the setting drives (review of plans 74-75, M3)
            _check_pool_room(db, typed.get("workers", ""))
        instance_settings.set_run_settings(db, typed, typed.get("http_allowed_hosts", ""), actor=user, ip=client_ip(request))
    except Invalid as refused:
        return page.refused(request, db, user, "runs", problems_of(refused), form=typed)
    db.commit()
    if not runners.fixed:  # this server at once; the others within FOLLOW_EVERY (plan 75)
        runners.resize(instance_settings.run_workers(db))
    return page.back("runs", "runs_saved")


POOL_TOO_SMALL = N_("PostgreSQL lets in {room} connections (max_connections less the reserved); {count} runs at once "
                    "need {need} on each server. Choose fewer, or raise max_connections on the server.")


def _check_pool_room(db: Session, typed: str) -> None:
    """A count of runs at once whose pool PostgreSQL would not let in is refused at its field (plan 75); a count that is
    no number is the range check's."""
    count = whole(typed, 0, 10**9)
    if count is None or count == instance_settings.run_workers(db):
        return  # no number (the range check's), or no change: a save of other limits is never held (review M3)
    room = db_pool.server_room(db)
    if room is None:
        return
    size, on = db_pool.chosen(db, count)
    need = size if on else db_pool.default_size(count)
    if need > room:
        raise Invalid([FieldProblem("workers", POOL_TOO_SMALL, {"room": room, "count": count, "need": need})])
