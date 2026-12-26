# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Log → Rotation (plan 88): the same card at each of the three logs (flowyard.log_rotation), Rotate now, and the
older logs with their download."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from sqlalchemy.orm import Session

from ... import applog, audit, i18n, instance_settings, log_rotation, tasks
from ...i18n_keys import N_
from ...log_rotation import BACKUPS, KEYS, ROTATED, UNITS, Asked
from ...models import User
from ...projects import Invalid
from ...task_jobs import Tools
from ..base import DB, client_ip, posted_texts, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, Problem, problems_of
from ..overview import relative_time
from . import page

router = APIRouter()
NO_SUCH_LOG = N_("There is no such log here.")
NOT_PUT_ASIDE = N_("The log could not be put aside: {problem}")
WAIT = 10.0  # seconds for a rotation asked for here, so that the page that follows shows it


def context(request: Request, db: Session, name: str, file: str) -> dict[str, Any]:
    """What the card and the list of the older logs show; `file`: the one of the application log that is shown."""
    settings, zone = request.app.state.settings, instance_settings.time_zone(db)
    older = applog.backups(settings, file) if name == "app" else log_rotation.older(settings, name)
    return {"rotation": {"name": name, "chosen": log_rotation.load(db, name), "ranges": UNITS, "most": BACKUPS[1],
                         "size": None if name == "app" else page.size_text(log_rotation.size(db, name)),
                         "looks": tasks.schedule(db, "log_rotation").on},
            "older": [{"name": one.name, "size": page.size_text(one.size_bytes), "saved": relative_time(one.saved_at, zone),
                       "href": f"/settings/log/download?{urlencode({'log': name, 'file': one.name})}"} for one in older]}


def _known(name: str) -> str:
    if name not in KEYS:
        raise HTTPException(404)
    return name


def _back(name: str, code: str) -> Response:
    return RedirectResponse(f"/settings?section=log&log_kind={name}&saved={code}#rotation", status_code=303)


@router.post("/settings/log/{name}/rotation")
def save_rotation(request: Request, name: str = Depends(_known), _csrf: None = Depends(require_csrf),
                  user: User = Depends(require_instance_admin), db: Session = DB,
                  typed: dict[str, str] = Depends(posted_texts)) -> Response:
    try:
        changed = log_rotation.save(db, name, typed, actor=user, ip=client_ip(request))
    except Invalid as invalid:
        return page.refused(request, db, user, "log", problems_of(invalid, prefix="rotation-"), form={"rotation": typed})
    db.commit()
    if name == "app":
        log_rotation.follow(db)
    else:
        log_rotation.prune(request.app.state.settings, name, log_rotation.load(db, name).backups)
    return _back(name, "log_rotation_saved" if changed else NOTHING_CHANGED)


@router.post("/settings/log/{name}/rotate")
def rotate_now(request: Request, name: str = Depends(_known), _csrf: None = Depends(require_csrf),
               user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    if name == "app":  # the file of the server that was asked
        try:
            rotated = applog.rotate()
        except OSError as error:
            return page.refused(request, db, user, "log", [Problem(NOT_PUT_ASIDE, values={"problem": error.strerror or str(error)})])
        if not rotated:
            return _back(name, "log_not_rotated")
        audit.record(db, ROTATED, actor=user, ip=client_ip(request), details={"log": name})
        db.commit()
        return _back(name, "log_rotated")
    state, asked = request.app.state, {name: Asked(user.id, client_ip(request))}
    db.rollback()  # nothing of the database is held while the task has it
    if not tasks.start_now(state.database, state.settings, "log_rotation", Tools(state.files, state.secret_box, asked), wait=WAIT):
        return _back(name, "task_busy")
    ended = tasks.state(db, "log_rotation")
    if ended["running"]:
        return _back(name, "log_rotation_started")
    if ended["outcome"] != "ok":
        return page.refused(request, db, user, "log", [Problem(ended["message"], values=ended["values"])])
    return _back(name, "log_rotated" if ended["values"][name] else "log_not_rotated")


@router.get("/settings/log/download")
def download(request: Request, log: str = "app", file: str = "", _user: User = Depends(require_instance_admin),
             db: Session = DB) -> Response:
    """A file of a log, whole and masked: the application log's own ones, and the older ones of each."""
    settings = request.app.state.settings
    if log == "app":
        path = applog.safe_path(settings, file, with_backups=True)
    else:
        path = log_rotation.path_of(settings, log, file) if log in KEYS else None
    if path is None:
        return Response(i18n.translate(NO_SUCH_LOG), status_code=404, media_type="text/plain; charset=utf-8")
    secrets = applog.known_secrets(db, settings, request.app.state.secret_box)
    return StreamingResponse(applog.masked_chunks(path, secrets), media_type="text/plain; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{path.name}"'})
