# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Runs (design of runs, B9), for the admins of the instance: how much of a step's data a
run keeps, how long a run may take, the caps of files, how long and how many runs are kept, the
internal hosts HTTP Request may call, and how much room the files of runs take."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import db_pool, instance_settings
from ...i18n_keys import N_
from ...models import User
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import Problem
from . import page

router = APIRouter()
FIELDS = tuple(key.removeprefix("runs.") for key in instance_settings.RUN_LIMITS)


def size_text(size: int) -> str:
    for unit, factor in (("GB", 2**30), ("MB", 2**20), ("kB", 2**10)):
        if size >= factor:
            return f"{size / factor:.1f} {unit}"
    return f"{size} B"


@page.section("runs")
def runs_context(request: Request, db: Session, _user: User) -> dict[str, Any]:
    values = {key.removeprefix("runs."): str(instance_settings._run_limit(db, key)) for key in instance_settings.RUN_LIMITS}
    runners = request.app.state.workers
    if runners.fixed:  # FLOWYARD_WORKERS says (plan 75): shown as it is, not changed here
        values["workers"] = str(runners.count)
    return {"run_settings": {"current": values, "ranges": {key.removeprefix("runs."): limits[1:]
                                                         for key, limits in instance_settings.RUN_LIMITS.items()},
                             "workers_fixed": runners.fixed, "sqlite": request.app.state.database.backend == "sqlite",
                             "hosts": "\n".join(instance_settings.http_allowed_hosts(db)),
                             "used": size_text(request.app.state.files.used_bytes(db))}}


@router.post("/settings/runs")
def save_runs(request: Request, _csrf: None = Depends(require_csrf), data_store_kb: str = Form(""),
              max_minutes: str = Form(""), file_max_mb: str = Form(""), files_max_mb: str = Form(""),
              keep_days: str = Form(""), keep_per_workflow: str = Form(""), versions_kept: str = Form(""),
              workers: str = Form(""), http_allowed_hosts: str = Form(""),
              user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    typed = {"data_store_kb": data_store_kb, "max_minutes": max_minutes, "file_max_mb": file_max_mb,
             "files_max_mb": files_max_mb, "keep_days": keep_days, "keep_per_workflow": keep_per_workflow,
             "versions_kept": versions_kept, "workers": workers}
    runners = request.app.state.workers
    if runners.fixed:  # the variable's (plan 75): the stored one stays
        typed["workers"] = str(instance_settings.run_workers(db))
    try:
        if not runners.fixed:  # a server the setting drives (review of plans 74-75, M3)
            _check_pool_room(db, typed["workers"])
        instance_settings.set_run_settings(db, typed, http_allowed_hosts, actor=user, ip=client_ip(request))
    except instance_settings.RunSettingsInvalid as refused:
        db.rollback()
        return page.settings_page(request, db, user, "runs", status_code=422,
                                  problems=[Problem(message, field=field, values=values)
                                            for field, (message, values) in refused.problems.items()],
                                  form={**typed, "http_allowed_hosts": http_allowed_hosts})
    db.commit()
    if not runners.fixed:  # this server at once; the others within FOLLOW_EVERY (plan 75)
        runners.resize(instance_settings.run_workers(db))
    return RedirectResponse("/settings?section=runs&saved=runs_saved", status_code=303)


POOL_TOO_SMALL = N_("PostgreSQL lets in {room} connections (max_connections less the reserved); {count} runs at once "
                    "need {need} on each server. Choose fewer, or raise max_connections on the server.")


def _check_pool_room(db: Session, typed: str) -> None:
    """A count of runs at once whose pool PostgreSQL would not let in is refused at its field (plan 75); a count that is
    no number is the range check's."""
    text = typed.strip()
    if not (text.isascii() and text.isdigit() and len(text) <= 9) or int(text) == instance_settings.run_workers(db):
        return  # no number (the range check's), or no change: a save of other limits is never held (review M3)
    room = db_pool.server_room(db)
    if room is None:
        return
    count = int(text)
    size, on = db_pool.chosen(db, count)
    need = size if on else db_pool.default_size(count)
    if need > room:
        raise instance_settings.RunSettingsInvalid({"workers": (POOL_TOO_SMALL,
                                                                {"room": room, "count": count, "need": need})})
