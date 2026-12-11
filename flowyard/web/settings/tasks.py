# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Tasks (plan 30, Task 5; spec 2026-12-03 evening, §5), for the admins of the instance: the maintenance
tasks with their schedule, Run now, the last run and what it said; Backup's when, how often, how many and where; the
backups with Download and Restore (confirmed; the restore is done by the restart that follows, before the database
opens)."""
from __future__ import annotations

import json
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from starlette.background import BackgroundTask
from sqlalchemy.orm import Session

from ... import audit, backup_remote, backups, instance_settings, restart, tasks
from ...backup_places import PlaceFailed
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


def _folders_here(request: Request, db: Session) -> list[Path]:
    """Where backups lie in the data folder: the schedule's folder, and the one a backup to a place is made in (one
    that could not be sent stays there; code review of 1.2.0, I4)."""
    found = [_folder(request, db), request.app.state.settings.data_dir / "backups"]
    return [one for at, one in enumerate(found) if one not in found[:at]]


def _here(request: Request, db: Session, name: str) -> tuple[Path, Any] | None:
    """(its folder, the backup) of a backup in the data folder, or None."""
    for folder in _folders_here(request, db):
        try:
            return folder, backups.find(folder, name)
        except backups.RestoreRefused:
            continue
    return None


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
    place, problem = backup_remote.place_of(db, request.app.state.secret_box), None
    here = [{"name": one.name, "made_at": _when(one.meta.get("made_at"), zone), "kind": one.meta.get("kind"),
             "size": size_text(int(one.meta.get("size") or 0)), "here": place is not None, "at": one.meta.get("made_at")}
            for folder_here in _folders_here(request, db) for one in backups.listing(folder_here)]
    found = here
    if place is not None:  # the place's (plan 77), and those the data folder keeps (code review of 1.2.0, I4)
        try:
            names = {one["name"] for one in here}
            found = here + [{"name": one["name"], "made_at": _when(one["modified"], zone), "kind": None,
                             "size": size_text(one["size"]), "here": False, "at": str(one["modified"] or "")}
                            for one in backup_remote.listing(place) if one["name"] not in names]
        except PlaceFailed as failed:
            problem = {"message": failed.message, "values": failed.values}
        found.sort(key=lambda one: str(one["made_at"]), reverse=True)
    stored = instance_settings.get(db, backups.LAST_RESTORE_KEY)
    last_restore = json.loads(stored) if stored else None
    listed = []
    for name, task in tasks.TASKS.items():
        chosen, state = tasks.schedule(db, name), tasks.state(db, name)
        listed.append({"name": name, "label": task.label, "description": task.description, "schedule": chosen,
                       "state": {**state, "started": _when(state["last_started_at"], zone),
                                 "ended": _when(state["last_ended_at"], zone)},
                       "next": _when(next_slot(chosen, now, zone), zone)})
    chosen_place = backup_remote.stored(db)
    return {"tasks": listed, "zone": zone.key, "backup": {
        "folder": backup_remote.label(db) or str(folder),
        "place": {**chosen_place, "kept": sorted(backup_remote.has_secrets(db))}, "place_problem": problem,
        "list": found[:LISTED],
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
    box = request.app.state.secret_box
    place = backup_remote.place_of(db, box)
    work, kept_here = None, _here(request, db, name)
    try:
        if kept_here is not None:  # in the data folder first (code review of 1.2.0, I4)
            found = kept_here[1]
        elif place is None:
            raise backups.RestoreRefused(backups.NOT_A_BACKUP)
        else:  # fetched from the place, decrypted (plan 77), then packed as one from the folder
            work = tempfile.mkdtemp(prefix="flowyard-fetched-", dir=request.app.state.settings.data_dir)
            found = backup_remote.fetch(place, name, Path(work), backup_remote.password(db, box))
    except backups.RestoreRefused:
        _gone(work)
        raise HTTPException(404) from None
    except PlaceFailed as failed:
        _gone(work)
        return page.settings_page(request, db, user, "tasks", status_code=502,
                                  problems=[Problem(failed.message, values=failed.values)])
    audit.record(db, "backups.downloaded", actor=user, ip=client_ip(request), details={"backup": name})
    db.commit()
    packed = backups.archive(found)  # the backup with its .json: what a restore elsewhere needs (review I1)
    _gone(work)
    return FileResponse(packed, filename=f"{found.name}.tar", media_type="application/x-tar",
                        background=BackgroundTask(packed.unlink, missing_ok=True))


def _gone(work: str | None) -> None:
    if work is not None:
        shutil.rmtree(work, ignore_errors=True)


@router.post("/settings/backups/{name}/restore")
def restore(request: Request, name: str, _csrf: None = Depends(require_csrf), confirm: str = Form(""),
            user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    folder = _folder(request, db)
    if confirm != "1":
        return page.settings_page(request, db, user, "tasks", status_code=422,
                                  problems=[Problem(CONFIRM, field=f"confirm-{name}")], open_form=f"restore-{name}")
    try:
        place = backup_remote.place_of(db, request.app.state.secret_box)
        kept_here = _here(request, db, name)
        if kept_here is not None:  # in the data folder first (code review of 1.2.0, I4)
            folder = kept_here[0]
        elif place is not None:  # fetched from the place into the data folder, decrypted (plan 77), then as before
            folder = request.app.state.settings.data_dir / "backups-fetched"
            shutil.rmtree(folder, ignore_errors=True)
            backup_remote.fetch(place, name, folder, backup_remote.password(db, request.app.state.secret_box))
        backups.ask_restore(request.app.state.settings, request.app.state.database, folder, name)
    except PlaceFailed as failed:
        return page.settings_page(request, db, user, "tasks", status_code=502,
                                  problems=[Problem(failed.message, values=failed.values)])
    except backups.RestoreRefused as refused:
        if refused.key == backups.NOT_A_BACKUP:
            raise HTTPException(404) from None
        return page.settings_page(request, db, user, "tasks", status_code=422,
                                  problems=[Problem(refused.key, values=refused.values)])
    audit.record(db, "backups.restore_asked", actor=user, ip=client_ip(request), details={"backup": name})
    db.commit()
    restart.schedule(request.app)
    return waiting_page(RESTORING_TITLE, RESTORING_TEXT, "/settings?section=tasks")


PLACE_FIELDS = ("kind", *(name for names in backup_remote.FIELDS.values() for name in names),
                *backup_remote.ALL_SECRETS, *(f"clear_{name}" for name in backup_remote.ALL_SECRETS))


async def _typed_place(request: Request) -> dict[str, str]:
    form = await request.form()
    return {name: str(form.get(name) or "") for name in PLACE_FIELDS}


def _field_problems(invalid: backup_remote.PlaceInvalid) -> list[Problem]:
    return [Problem(message, field=f"place-{field}") for field, message in invalid.problems.items()]


def _place_refused(request: Request, db: Session, user: User, typed: dict[str, str], problems: list[Problem],
                   status: int = 422) -> Response:
    shown = {name: value for name, value in typed.items() if name not in backup_remote.ALL_SECRETS}
    return page.settings_page(request, db, user, "tasks", status_code=status, problems=problems,
                              form={"task": "place", **shown})


@router.post("/settings/backups/place")
async def save_place(request: Request, _csrf: None = Depends(require_csrf),
                     user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    """Where the backups go (plan 77): the folder, S3, Azure Blob or WebDAV; a secret left empty keeps the one kept."""
    typed = await _typed_place(request)
    try:
        backup_remote.save(db, request.app.state.secret_box, typed, actor=user, ip=client_ip(request))
    except backup_remote.PlaceInvalid as refused:
        db.rollback()
        return _place_refused(request, db, user, typed, _field_problems(refused))
    db.commit()
    return _back("backups_place_saved")


@router.post("/settings/backups/place/test")
async def test_place(request: Request, _csrf: None = Depends(require_csrf),
                     user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    """Test and save: the typed place takes, lists and deletes a small file; when it does, it is saved."""
    typed = await _typed_place(request)
    box = request.app.state.secret_box
    try:
        backup_remote.try_typed(db, box, typed)
        backup_remote.save(db, box, typed, actor=user, ip=client_ip(request))
    except backup_remote.PlaceInvalid as refused:
        db.rollback()
        return _place_refused(request, db, user, typed, _field_problems(refused))
    except PlaceFailed as failed:
        db.rollback()
        return _place_refused(request, db, user, typed, [Problem(failed.message, values=failed.values)], 502)
    db.commit()
    return _back("backups_place_works")
