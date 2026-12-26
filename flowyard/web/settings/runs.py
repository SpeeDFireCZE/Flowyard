# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Runs (design of runs, B9), for the admins of the instance: how much of a step's data a
run keeps, how long a run may take, the caps of files, how long and how many runs are kept, the
internal hosts HTTP Request may call, and how much room the files of runs take."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import db_pool, instance_settings
from ...i18n_keys import N_
from ...models import User
from ...projects import FieldProblem, Invalid
from ...whole_numbers import whole
from ..base import DB, client_ip, posted_texts, require_csrf, require_instance_admin
from ..forms import problems_of
from . import page

router = APIRouter()


@page.section("runs")
def runs_context(request: Request, db: Session, _user: User) -> dict[str, Any]:
    values = {key.removeprefix("runs."): str(instance_settings.run_limit(db, key)) for key in instance_settings.RUN_LIMITS}
    runners = request.app.state.workers
    if runners.fixed:  # FLOWYARD_WORKERS says (plan 75): shown as it is, not changed here
        values["workers"] = str(runners.count)
    return {"run_settings": {"current": values, "ranges": {key.removeprefix("runs."): limits[1:]
                                                         for key, limits in instance_settings.RUN_LIMITS.items()},
                             "workers_fixed": runners.fixed, "sqlite": request.app.state.database.backend == "sqlite",
                             "hosts": "\n".join(instance_settings.http_allowed_hosts(db)),
                             "used": page.size_text(request.app.state.files.used_bytes(db))}}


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
