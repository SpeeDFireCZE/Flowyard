# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Runs (design of runs, B9), for the admins of the instance: how much of a step's data a
run keeps, how long a run may take, the caps of files, how long and how many runs are kept, the
internal hosts HTTP Request may call, and how much room the files of runs take."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import instance_settings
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
    return {"run_settings": {"current": values, "ranges": {key.removeprefix("runs."): limits[1:]
                                                         for key, limits in instance_settings.RUN_LIMITS.items()},
                             "hosts": "\n".join(instance_settings.http_allowed_hosts(db)),
                             "used": size_text(request.app.state.files.used_bytes(db))}}


@router.post("/settings/runs")
def save_runs(request: Request, _csrf: None = Depends(require_csrf), data_store_kb: str = Form(""),
              max_minutes: str = Form(""), file_max_mb: str = Form(""), files_max_mb: str = Form(""),
              keep_days: str = Form(""), keep_per_workflow: str = Form(""), versions_kept: str = Form(""),
              http_allowed_hosts: str = Form(""),
              user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    typed = {"data_store_kb": data_store_kb, "max_minutes": max_minutes, "file_max_mb": file_max_mb,
             "files_max_mb": files_max_mb, "keep_days": keep_days, "keep_per_workflow": keep_per_workflow,
             "versions_kept": versions_kept}
    try:
        instance_settings.set_run_settings(db, typed, http_allowed_hosts, actor=user, ip=client_ip(request))
    except instance_settings.RunSettingsInvalid as refused:
        db.rollback()
        return page.settings_page(request, db, user, "runs", status_code=422,
                                  problems=[Problem(message, field=field, values=values)
                                            for field, (message, values) in refused.problems.items()],
                                  form={**typed, "http_allowed_hosts": http_allowed_hosts})
    db.commit()
    return RedirectResponse("/settings?section=runs&saved=runs_saved", status_code=303)
