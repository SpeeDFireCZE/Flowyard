# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Database (plan 48; spec 2026-12-05 database move; the idea from the owner's Jellyscope): the database
Flowyard uses now, Test of another one, and Move the data: the target prepared and found empty, then maintenance (a
bar for everybody, no changes, the runs given two minutes), the copy, the choice saved into database.json, the move
audited (in both: the event is written before the copy), and the restart. A failure keeps the old database and ends
the maintenance; the page says which table and why. With FLOWYARD_DATABASE_URL the variable decides: nothing is
offered."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from ... import audit, db_pool, dbchoice, dbmove, i18n, maintenance, restart
from ...dbchoice import FILL_IN, choice_of, typed_of
from ...i18n_keys import N_
from ...models import User, utcnow
from ...projects import Invalid
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import Problem, problems_of
from . import page
from .updates import waiting_page

log = logging.getLogger("flowyard.database_move")

SAME = N_("Flowyard uses this database now.")
VARIABLE = N_("FLOWYARD_DATABASE_URL decides the database: change it there, then restart Flowyard.")
NOT_REACHED = N_("The database does not answer: {detail}")
EMPTY = N_("The database is reachable and empty: the data can move there.")
HOLDS = N_("The database is reachable but holds Flowyard's data already ({tables}): Flowyard never writes over it.")
TICK = N_("Tick that Flowyard pauses and restarts for the move.")
RUNNING = N_("A move of the database runs already.")
SETTLE = 3.0  # seconds after the runs: work begun before the maintenance writes its end
FAILED = N_("The move stopped at {table}, nothing was changed: {detail}")
FAILED_SOMEWHERE = N_("The move stopped, nothing was changed: {detail}")
MOVING_TITLE = N_("Moving the database")
MOVING_TEXT = N_("Flowyard moves its data and then restarts on the new database. This page opens Settings when it is "
                 "back.")

router = APIRouter()


def _in_the_background(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="flowyard-database-move", daemon=True).start()


@page.section("database")
def database_context(request: Request, db: Session, _user: User) -> dict[str, Any]:
    settings = request.app.state.settings
    count = request.app.state.workers.count  # runs at once now (plan 75: Settings → Runs or the variable)
    size, on = db_pool.chosen(db, count)
    return {"database": {"now": dbchoice.described_url(settings.database_url),
                         "variable": settings.database_from == "variable",
                         "failure": getattr(request.app.state, "move_failure", None),
                         "moving": maintenance.on(), "pool": request.app.state.database.pool_status(),
                         "pool_default": db_pool.default_size(count), "pool_size": size, "pool_on": on,
                         "pool_low": db_pool.lowest(count)}}


async def _target(request: Request) -> tuple[dict[str, str], dict[str, Any] | None, str | None, dict[str, Any]]:
    """(what was typed, the target's choice, why not, the form) of a Test or a Move."""
    form = await request.form()
    typed = typed_of(form)
    settings = request.app.state.settings
    if settings.database_from == "variable":
        return typed, None, VARIABLE, form
    # a whole path here (the signed-in admin's; security review of 1.1.2, I1), a file name only at the first start
    choice, problem = choice_of(typed, str(form.get("password") or ""), settings.data_dir, anywhere=True)
    if choice is not None and dbchoice.url_of(choice, settings.data_dir) == settings.database_url:
        return typed, None, SAME, form
    return typed, choice, problem, form


def _found(url: str) -> tuple[str, dict[str, Any], bool]:
    """(a sentence, its values, whether the data may move there) of the database at `url`."""
    unreachable = dbchoice.check(url)
    if unreachable is not None:
        return NOT_REACHED, {"detail": str(unreachable)[:300]}, False
    holding = dbmove.holds_data(url)
    if holding:
        return HOLDS, {"tables": ", ".join(holding[:8]) + (" …" if len(holding) > 8 else "")}, False
    return EMPTY, {}, True


def _refused(request: Request, db: Session, user: User, typed: dict[str, str], message: str,
             values: dict[str, Any] | None = None) -> Response:
    return page.settings_page(request, db, user, "database", problems=[Problem(message, values=values or {})],
                              form={"database": typed}, status_code=422)


@router.post("/settings/database/test")
async def test(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
               db: Session = Depends(get_db)) -> Response:
    typed, choice, problem, _form = await _target(request)
    if choice is None:
        return _refused(request, db, user, typed, problem or FILL_IN)
    message, values, fine = await run_in_threadpool(_found, dbchoice.url_of(choice, request.app.state.settings.data_dir))
    if not fine:
        return _refused(request, db, user, typed, message, values)
    return page.settings_page(request, db, user, "database",
                              form={"database": typed, "result": i18n.translate_with(message, None, **values)})


@router.post("/settings/database/pool")
async def save_pool(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
                    db: Session = Depends(get_db)) -> Response:
    """PostgreSQL's pool (plan 56): on or off and the most connections, applied at once."""
    database = request.app.state.database
    if database.backend != "postgresql":
        raise HTTPException(404)
    form = await request.form()
    workers = request.app.state.workers.count
    try:
        db_pool.save(db, str(form.get("pool_size") or ""), form.get("pool") == "1", workers=workers, actor=user,
                     ip=client_ip(request))
    except Invalid as refused:
        db.rollback()
        return page.settings_page(request, db, user, "database", status_code=422, problems=problems_of(refused),
                                  form={"pool_size": str(form.get("pool_size") or "")})
    db.commit()
    await run_in_threadpool(db_pool.apply_saved, database, workers)
    return RedirectResponse("/settings?section=database&saved=database_pool#pool", status_code=303)


@router.post("/settings/database/move")
async def move(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
               db: Session = Depends(get_db)) -> Response:
    typed, choice, problem, form = await _target(request)
    if choice is None:
        return _refused(request, db, user, typed, problem or FILL_IN)
    if form.get("understood") != "1":
        return _refused(request, db, user, typed, TICK)
    settings = request.app.state.settings
    url = dbchoice.url_of(choice, settings.data_dir)
    if not maintenance.try_begin(maintenance.MOVING):  # one move at a time (review of plans 48 and 49, I1)
        return _refused(request, db, user, typed, RUNNING)
    try:  # off the event loop: a target that does not answer takes seconds (I3)
        refusal = await run_in_threadpool(_ready, url)
    except Exception as error:  # noqa: BLE001 - said on the page; nothing was changed
        refusal = (FAILED_SOMEWHERE, {"detail": str(error)[:300]})
    if refusal is not None:
        maintenance.end()
        return _refused(request, db, user, typed, *refusal)
    actor, ip = user.email, client_ip(request)
    described = {"from": dbchoice.described_url(settings.database_url), "to": dbchoice.described_url(url)}
    app = request.app
    app.state.move_failure = None
    _in_the_background(lambda: _move(app, choice, url, actor, ip, described))
    return waiting_page(MOVING_TITLE, MOVING_TEXT, "/settings?section=database", progress=PROGRESS_PATH)


PROGRESS_PATH = "/settings/database/move-progress"


@router.get(PROGRESS_PATH)
def move_progress(request: Request, _user: User = Depends(require_instance_admin)) -> JSONResponse:
    """The move as it goes, for its waiting page (plan 55): its phase, the table and the rows written of all, the
    seconds since it began; a failure's sentence once it ended so."""
    found = maintenance.state()
    answer: dict[str, Any] = {"running": False, "phase": None, "says": "", "table": None, "done": 0, "total": 0,
                              "seconds": 0}
    if found["on"]:
        phase = found["phase"]
        answer.update(running=True, phase=phase, table=found["table"], done=found["done"], total=found["total"],
                      says=i18n.translate(maintenance.PHASES[phase]) if phase in maintenance.PHASES else "",
                      seconds=round((utcnow() - found["since"]).total_seconds(), 1) if found["since"] else 0)
    answer["failed"] = getattr(request.app.state, "move_failure", None)
    return JSONResponse(answer, headers={"Cache-Control": "no-store"})


def _ready(url: str) -> tuple[str, dict[str, Any]] | None:
    """The target reachable, prepared and empty; else the sentence and its values."""
    message, values, fine = _found(url)
    if not fine:
        return message, values
    dbmove.prepare(url)
    holding = dbmove.holds_data(url)
    if holding:  # made between the check and now: never written over
        return HOLDS, {"tables": ", ".join(holding[:8])}
    return None


def _move(app: Any, choice: dict[str, Any], url: str, actor: str, ip: str | None, described: dict[str, str]) -> None:
    """The move itself, in its own thread (the maintenance already on): the runs drained, a moment for the loops at
    work, the copy, the choice, the restart; a failure ends the maintenance, keeps the old database and puts its
    choice back."""
    copied = saved = False
    data_dir = app.state.settings.data_dir
    try:
        before = dbchoice.load(data_dir)
    except dbchoice.Damaged:
        before = None
    try:
        workers = getattr(app.state, "workers", None)
        if workers is not None:
            maintenance.progress("waiting")
            maintenance.step(i18n.translate(maintenance.PHASES["waiting"]))
            workers.drain(120)
        time.sleep(SETTLE)  # a look at a mailbox or a task begun before the maintenance ends its writes (I2)
        with app.state.database.session() as db:  # written before the copy: in both databases
            audit.record(db, "database.moved", actor_email=actor, target_type="instance", target_id="database",
                         details=described, ip=ip)
        report = dbmove.copy(app.state.database.engine, url,
                             progress=lambda table, done, total: maintenance.progress("copying", table=table,
                                                                                      done=done, total=total))
        maintenance.progress("restarting", done=report.rows, total=report.rows)  # the bar stays full
        maintenance.step(i18n.translate(maintenance.PHASES["restarting"]))
        copied = True
        dbchoice.save(data_dir, choice)
        saved = True
        log.warning("the database moved to %s (%s rows); Flowyard restarts", described["to"], report.rows)
        app.state.restarting = True
        restart.schedule(app)
    except Exception as error:  # noqa: BLE001 - the old database goes on; the page says why
        log.exception("the database could not move")
        if saved:  # the old choice back: the next start must not land on an emptied target (M2)
            try:
                if before is not None:
                    dbchoice.save(data_dir, before)
                else:
                    (data_dir / dbchoice.FILE).unlink(missing_ok=True)
            except OSError:
                log.exception("the old choice of the database could not be put back")
        if copied:
            try:
                dbmove.empty(url)
            except Exception:  # noqa: BLE001 - said in the log; the target is never chosen
                log.exception("the target of a failed move could not be emptied")
        failure = error if isinstance(error, dbmove.MoveFailed) else dbmove.MoveFailed(None, str(error)[:300])
        app.state.move_failure = i18n.translate_with(FAILED if failure.table else FAILED_SOMEWHERE, None,
                                                     table=failure.table or "", detail=failure.detail)
        try:
            with app.state.database.session() as db:
                audit.record(db, "database.move_failed", actor_email=actor, target_type="instance",
                             target_id="database", details={**described, "table": failure.table}, ip=ip)
        except Exception:  # noqa: BLE001 - the failure is said on the page and in the log
            log.warning("the failed move could not be audited", exc_info=True)
        maintenance.end()
