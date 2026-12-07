# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Tasks (plan 30, Task 5; spec 2026-12-03 evening, §5), for the admins of the instance: the maintenance
tasks with their schedule, Run now, the last run and what it said; Backup's when, how often, how many and where; the
backups with Download and Restore (confirmed; the restore is done by the restart that follows, before the database
opens)."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from starlette.background import BackgroundTask
from sqlalchemy.orm import Session

from ... import audit, backups, instance_settings, restart, tasks
from ...i18n_keys import N_
from ...models import User, utcnow
from ...task_jobs import Tools
from ...task_schedule import ScheduleInvalid, next_slot
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import Problem
from . import page
from .runs import size_text
from .updates import waiting_page

router = APIRouter()
CONFIRM = N_("Tick that you know what the restore replaces.")
RESTORING_TITLE = N_("Restoring the backup")
RESTORING_TEXT = N_("Flowyard is restarting to restore the backup. As soon as it is up, you will be let through.")
LISTED = 50


def _folder(request: Request, db: Session) -> Any:
    return backups.folder_of(request.app.state.settings.data_dir, backups.schedule(db))


def _when(moment: Any, zone: Any) -> str:
    """A time in the instance's zone, as the page shows it ("" for none)."""
    if isinstance(moment, str):
        try:
            moment = datetime.fromisoformat(moment)
        except ValueError:
            return ""
    return moment.astimezone(zone).strftime("%Y-%m-%d %H:%M") if moment else ""


@page.section("tasks")
def tasks_context(request: Request, db: Session, _user: User) -> dict[str, Any]:
    zone, now = instance_settings.time_zone(db), utcnow()
    folder = _folder(request, db)
    found = backups.listing(folder)
    stored = instance_settings.get(db, backups.LAST_RESTORE_KEY)
    last_restore = json.loads(stored) if stored else None
    listed = []
    for name, task in tasks.TASKS.items():
        chosen, state = tasks.schedule(db, name), tasks.state(db, name)
        listed.append({"name": name, "label": task.label, "description": task.description, "schedule": chosen,
                       "state": {**state, "started": _when(state["last_started_at"], zone),
                                 "ended": _when(state["last_ended_at"], zone)},
                       "next": _when(next_slot(chosen, now, zone), zone)})
    return {"tasks": listed, "zone": zone.key, "backup": {
        "folder": str(folder),
        "list": [{"name": one.name, "made_at": _when(one.meta.get("made_at"), zone), "kind": one.meta.get("kind"),
                  "size": size_text(int(one.meta.get("size") or 0))} for one in found[:LISTED]],
        "more": max(0, len(found) - LISTED),
        "last_restore": {**last_restore, "when": _when(last_restore.get("at"), zone)} if last_restore else None,
    }}


def _back(saved: str) -> RedirectResponse:
    return RedirectResponse(f"/settings?section=tasks&saved={saved}", status_code=303)


@router.post("/settings/tasks/{name}")
def save_schedule(request: Request, name: str, _csrf: None = Depends(require_csrf), on: str = Form(""),
                  at: str = Form(""), every: str = Form(""), hours: str = Form(""), days: str = Form(""),
                  weekday: str = Form(""), keep: str = Form(""), folder: str = Form(""), files: str = Form(""),
                  user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    """A task's schedule (plan 31: each its own; Backup's with how many and where). A field's problem is under the
    field of that task's card (field-<task>-<field>)."""
    if name not in tasks.TASKS:
        raise HTTPException(404)
    typed = {"on": on, "at": at, "every": every, "hours": hours, "days": days, "weekday": weekday, "keep": keep,
             "folder": folder, "files": files}
    try:
        tasks.save_schedule(db, name, typed, actor=user, ip=client_ip(request))
    except ScheduleInvalid as refused:
        db.rollback()
        return page.settings_page(request, db, user, "tasks", status_code=422,
                                  problems=[Problem(message, field=f"{name}-{field}", values=values)
                                            for field, (message, values) in refused.problems.items()],
                                  form={"task": name, **typed})
    db.commit()
    return _back("backups_saved" if name == "backup" else "task_saved")


@router.post("/settings/tasks/{name}/run")
def run_now(request: Request, name: str, _csrf: None = Depends(require_csrf),
            user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    if name not in tasks.TASKS:
        raise HTTPException(404)
    audit.record(db, "tasks.run_now", actor=user, ip=client_ip(request), details={"task": name})
    db.commit()
    started = tasks.start_now(request.app.state.database, request.app.state.settings, name,
                              Tools(request.app.state.files, request.app.state.secret_box))
    return _back("task_started" if started else "task_busy")


@router.get("/settings/backups/{name}")
def download(request: Request, name: str, user: User = Depends(require_instance_admin),
             db: Session = Depends(get_db)) -> Response:
    try:
        found = backups.find(_folder(request, db), name)
    except backups.RestoreRefused:
        raise HTTPException(404) from None
    audit.record(db, "backups.downloaded", actor=user, ip=client_ip(request), details={"backup": name})
    db.commit()
    packed = backups.archive(found)  # the backup with its .json: what a restore elsewhere needs (review I1)
    return FileResponse(packed, filename=f"{found.name}.tar", media_type="application/x-tar",
                        background=BackgroundTask(packed.unlink, missing_ok=True))


@router.post("/settings/backups/{name}/restore")
def restore(request: Request, name: str, _csrf: None = Depends(require_csrf), confirm: str = Form(""),
            user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    folder = _folder(request, db)
    if confirm != "1":
        return page.settings_page(request, db, user, "tasks", status_code=422,
                                  problems=[Problem(CONFIRM, field=f"confirm-{name}")], open_form=f"restore-{name}")
    try:
        backups.ask_restore(request.app.state.settings, request.app.state.database, folder, name)
    except backups.RestoreRefused as refused:
        if refused.key == backups.NOT_A_BACKUP:
            raise HTTPException(404) from None
        return page.settings_page(request, db, user, "tasks", status_code=422,
                                  problems=[Problem(refused.key, values=refused.values)])
    audit.record(db, "backups.restore_asked", actor=user, ip=client_ip(request), details={"backup": name})
    db.commit()
    restart.schedule(request.app)
    return waiting_page(RESTORING_TITLE, RESTORING_TEXT, "/settings?section=tasks")
