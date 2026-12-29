# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Tasks (plan 30, Task 5; spec 2026-12-03 evening, §5), for the admins of the instance: the maintenance
tasks with their schedule, Run now, the last run and what it said; Backup's when, how often, how many and where; the
backups with Download and Restore (confirmed; the restore is done by the restart that follows, before the database
opens)."""
from __future__ import annotations

import contextlib
import json
import secrets
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask
from starlette.datastructures import FormData
from sqlalchemy.orm import Session

from ... import audit, backup_remote, backups, instance_settings, restart, tasks
from ...backup_places import PlaceFailed
from ...i18n_keys import N_
from ...models import User, utcnow
from ...projects import Invalid
from ...task_jobs import Tools
from ...task_schedule import next_slot
from ..base import DB, client_ip, posted, posted_texts, require_csrf, require_instance_admin
from ..forms import Problem, problems_of
from ..overview import exact_time
from . import page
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
    return list(dict.fromkeys([_folder(request, db), request.app.state.settings.data_dir / "backups"]))


def _here(request: Request, db: Session, name: str) -> backups.Backup | None:
    """The backup in the data folder, or None."""
    for folder in _folders_here(request, db):
        with contextlib.suppress(backups.RestoreRefused):
            return backups.find(folder, name)
    return None


def _when(moment: Any, zone: Any) -> str:
    """A time in the instance's zone, as the page shows it ("" for none)."""
    if isinstance(moment, str):
        try:
            moment = datetime.fromisoformat(moment)
        except ValueError:
            return ""
    return exact_time(moment, zone)


@page.section("tasks")
def tasks_context(request: Request, db: Session, _user: User) -> dict[str, Any]:
    zone, now = instance_settings.time_zone(db), utcnow()
    folder = _folder(request, db)
    place, problem = backup_remote.place_of(db, request.app.state.secret_box), None
    here = [{"name": one.name, "made_at": _when(one.meta.get("made_at"), zone), "kind": one.meta.get("kind"),
             "size": page.size_text(int(one.meta.get("size") or 0)), "here": place is not None}
            for folder_here in _folders_here(request, db) for one in backups.listing(folder_here)]
    found = here
    if place is not None:  # the place's (plan 77), and those the data folder keeps (code review of 1.2.0, I4)
        try:
            names = {one["name"] for one in here}
            found = here + [{"name": one["name"], "made_at": _when(one["modified"], zone), "kind": None,
                             "size": page.size_text(one["size"]), "here": False}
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


@router.get("/settings/tasks/running")
def running_now(_user: User = Depends(require_instance_admin), db: Session = DB) -> dict[str, list[str]]:
    """The tasks that run: the page asks while one does (static/js/tasks.js), and shows how it ended."""
    return {"running": tasks.running(db)}


@router.post("/settings/tasks/{name}")
def save_schedule(request: Request, name: str, _csrf: None = Depends(require_csrf),
                  user: User = Depends(require_instance_admin), db: Session = DB,
                  typed: dict[str, str] = Depends(posted_texts)) -> Response:
    """A task's schedule (plan 31: each its own; Backup's with how many and where). A field's problem is under the
    field of that task's card (field-<task>-<field>)."""
    if name not in tasks.TASKS:
        raise HTTPException(404)
    try:
        tasks.save_schedule(db, name, typed, actor=user, ip=client_ip(request))
    except Invalid as refused:
        return page.refused(request, db, user, "tasks", problems_of(refused, prefix=f"{name}-"), form={**typed, "task": name})
    db.commit()
    return page.back("tasks", "backups_saved" if name == "backup" else "task_saved")


@router.post("/settings/tasks/{name}/run")
def run_now(request: Request, name: str, _csrf: None = Depends(require_csrf),
            user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    if name not in tasks.TASKS:
        raise HTTPException(404)
    audit.record(db, "tasks.run_now", actor=user, ip=client_ip(request), details={"task": name})
    db.commit()
    started = tasks.start_now(request.app.state.database, request.app.state.settings, name,
                              Tools(request.app.state.files, request.app.state.secret_box))
    return page.back("tasks", "task_started" if started else "task_busy")


@router.get("/settings/backups/{name}")
def download(request: Request, name: str, user: User = Depends(require_instance_admin),
             db: Session = DB) -> Response:
    box = request.app.state.secret_box
    place = backup_remote.place_of(db, box)
    kept_here = _here(request, db, name)
    with tempfile.TemporaryDirectory(prefix="flowyard-fetched-", dir=request.app.state.settings.data_dir) as work:
        try:
            if kept_here is not None:  # in the data folder first (code review of 1.2.0, I4)
                found = kept_here
            elif place is None:
                raise HTTPException(404)
            else:  # fetched from the place, decrypted (plan 77), then packed as one from the folder
                found = backup_remote.fetch(place, name, Path(work), backup_remote.password(db, box))
        except backups.RestoreRefused:
            raise HTTPException(404) from None
        except PlaceFailed as failed:
            return page.refused(request, db, user, "tasks", [Problem(failed.message, values=failed.values)], status_code=502)
        audit.record(db, "backups.downloaded", actor=user, ip=client_ip(request), details={"backup": name})
        db.commit()
        packed = backups.archive(found)  # the backup with its .json: what a restore elsewhere needs (review I1)
    return FileResponse(packed, filename=f"{found.name}.tar", media_type="application/x-tar",
                        background=BackgroundTask(packed.unlink, missing_ok=True))


@router.post("/settings/backups/{name}/restore")
def restore(request: Request, name: str, _csrf: None = Depends(require_csrf), confirm: str = Form(""),
            user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    folder, waits = _folder(request, db), False
    if confirm != "1":
        return page.refused(request, db, user, "tasks", [Problem(CONFIRM, field=f"confirm-{name}")], dialog=f"restore-{name}")
    # a folder of its own: of two asked at once one took the other's backup away
    fetched = request.app.state.settings.data_dir / backups.FETCHED / secrets.token_hex(8)
    try:
        place = backup_remote.place_of(db, request.app.state.secret_box)
        kept_here = _here(request, db, name)
        if kept_here is not None:  # in the data folder first (code review of 1.2.0, I4)
            folder = kept_here.path.parent
        elif place is not None:  # fetched from the place into the data folder, decrypted (plan 77), then as before
            folder = fetched
            backup_remote.fetch(place, name, folder, backup_remote.password(db, request.app.state.secret_box))
        backup = backups.restorable(request.app.state.settings, request.app.state.database, folder, name)
        audit.record(db, "backups.restore_asked", actor=user, ip=client_ip(request), details={"backup": name})
        db.commit()
        backups.ask_restore(request.app.state.settings, backup)
        waits = True
    except PlaceFailed as failed:
        return page.refused(request, db, user, "tasks", [Problem(failed.message, values=failed.values)], status_code=502)
    except backups.RestoreRefused as refused:
        if refused.key == backups.NOT_A_BACKUP:
            raise HTTPException(404) from None
        return page.refused(request, db, user, "tasks", [Problem(refused.key, values=refused.values)])
    finally:
        if not waits:  # decrypted, and nobody would take it away before the next restore
            shutil.rmtree(fetched, ignore_errors=True)
    restart.schedule(request.app)
    return waiting_page(RESTORING_TITLE, RESTORING_TEXT, "/settings?section=tasks")


PLACE_FIELDS = ("kind", *(name for names in backup_remote.FIELDS.values() for name in names),
                *backup_remote.ALL_SECRETS, *(f"clear_{name}" for name in backup_remote.ALL_SECRETS))


def _typed_place(form: FormData = Depends(posted)) -> dict[str, str]:
    return {name: str(form.get(name) or "") for name in PLACE_FIELDS}


def _place_refused(request: Request, db: Session, user: User, typed: dict[str, str], problems: list[Problem],
                   status: int = 422) -> Response:
    shown = {name: value for name, value in typed.items() if name not in backup_remote.ALL_SECRETS}
    return page.refused(request, db, user, "tasks", problems, form={"task": "place", **shown}, status_code=status)


@router.post("/settings/backups/place")
def save_place(request: Request, _csrf: None = Depends(require_csrf),
               user: User = Depends(require_instance_admin), db: Session = DB,
               typed: dict[str, str] = Depends(_typed_place)) -> Response:
    """Where the backups go (plan 77): the folder, S3, Azure Blob or WebDAV; a secret left empty keeps the one kept."""
    try:
        backup_remote.save(db, request.app.state.secret_box, typed, actor=user, ip=client_ip(request))
    except Invalid as refused:
        return _place_refused(request, db, user, typed, problems_of(refused, prefix="place-"))
    db.commit()
    return page.back("tasks", "backups_place_saved")


@router.post("/settings/backups/place/test")
def test_place(request: Request, _csrf: None = Depends(require_csrf),
               user: User = Depends(require_instance_admin), db: Session = DB,
               typed: dict[str, str] = Depends(_typed_place)) -> Response:
    """Test and save: the typed place takes, lists and deletes a small file; when it does, it is saved."""
    box = request.app.state.secret_box
    try:
        backup_remote.try_typed(db, box, typed)
        backup_remote.save(db, box, typed, actor=user, ip=client_ip(request))
    except Invalid as refused:
        return _place_refused(request, db, user, typed, problems_of(refused, prefix="place-"))
    except PlaceFailed as failed:
        return _place_refused(request, db, user, typed, [Problem(failed.message, values=failed.values)], 502)
    db.commit()
    return page.back("tasks", "backups_place_works")
