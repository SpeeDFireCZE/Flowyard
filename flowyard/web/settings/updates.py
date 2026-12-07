# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Updates (design of the log and updates, A1, A3, A5, A6, D4): the running version, the
repository the releases come from, the daily check, "Check for updates", "Restart Flowyard", and
"Update and restart" in the window of a new release (templates/base.html).

The admins of the instance read the tab and change it (require_instance_admin; W1). An update
that went through answers with a page built here without a template: between the download and
the restart the code in memory is the old one and the templates on disk the new ones, so a page
from the templates could fail. Its script polls /healthz until the process that answers started
after this one (STARTED_AT is put into the page by the server: the restart can come before the
script's first question) and then opens the overview. It is the one page with a script of its own
(a nonce in its Content-Security-Policy); the files of /static may already be the new version's."""
# Adapted from Jellyscope (jellyscope/web/settings/updates.py and templates/settings/general.html,
# same author).
from __future__ import annotations

import html
import json
import secrets
from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import audit, i18n, restart, updates
from ...i18n_keys import N_
from ...models import User
from ...projects import Invalid
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, Problem, problems_of
from ..overview import relative_time
from ..status import STARTED_AT
from . import page

router = APIRouter()

WAIT_TITLE = N_("Updating…")
WAIT_TEXT = N_("The new version is downloaded. Flowyard is restarting now. As soon as it is up, you will be let "
               "through.")
RESTART_TITLE = N_("Restarting…")
RESTART_TEXT = N_("Flowyard is restarting. As soon as it is up, you will be let through.")
WAIT_SLOW = N_("This is taking longer than it should.")
WAIT_AGAIN = N_("Try again")
# the database move's waiting page (plan 55)
MOVE_ROWS = N_("{done} of {total} rows")
MOVE_SINCE = N_("{time} since the start")
MOVE_LEFT = N_("about {time} left")
MOVE_BACK = N_("Back to Settings → Database")
WAIT_POLICY = ("default-src 'self'; object-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
               "img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")


def _result(state: updates.UpdateState) -> tuple[str, dict[str, str]] | None:
    """What the last check found, as a sentence (key and values); None before any check."""
    if state.last_error:
        return updates.CHECK_FAILED, {"error": state.last_error}
    if state.last_check is None:
        return None
    if state.latest is None:
        return updates.NO_RELEASE, {}
    if state.is_newer:
        return updates.NEW_VERSION, {"version": state.latest}
    return updates.CURRENT, {}


@page.section("updates")
def _updates(request: Request, db: Session, user: User) -> dict[str, Any]:
    state = updates.state(db)
    return {"update": {"state": state, "result": _result(state),
                       "last_check": relative_time(state.last_check) if state.last_check else None,
                       "reason": updates.why_no_update(request.app.state.settings)}}


def _back(code: str) -> Response:
    return RedirectResponse(f"/settings?section=updates&saved={code}", status_code=303)


@router.post("/settings/updates/check")
def check_now(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
              db: Session = Depends(get_db)) -> Response:
    updates.check(db, actor=user, ip=client_ip(request))
    db.commit()
    return _back("update_checked")


@router.post("/settings/updates/repository")
def save_repository(request: Request, _csrf: None = Depends(require_csrf), repository: str = Form(""),
                    user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    try:
        changed = updates.set_repository(db, user, repository[:300], ip=client_ip(request))
    except Invalid as error:
        return page.settings_page(request, db, user, "updates", problems=problems_of(error), status_code=422,
                                  form={"repository": repository[:300]})
    db.commit()
    return _back("update_repository_saved" if changed else NOTHING_CHANGED)


@router.post("/settings/updates/daily")
def save_daily(request: Request, _csrf: None = Depends(require_csrf), check_daily: str = Form(""),
               user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    changed = updates.set_daily(db, user, check_daily == "1", ip=client_ip(request))
    db.commit()
    return _back("update_daily_saved" if changed else NOTHING_CHANGED)


def _script_json(value: Any) -> str:
    """JSON safe inside <script>: a translation with "</script>" or "<!--" cannot end it."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


# The waiting page's own style and script (the page may not load the style sheets, which may be the new version's
# already): the colours of the dark theme (tokens.css, the Aurora's night). __STARTED__ and __WORDS__ are put in.
WAIT_STYLE = """
body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #0A0F22; color: #EEF1FF;
  font: 16px/1.5 system-ui, sans-serif; }
main { max-width: 28rem; padding: 24px; text-align: center; }
.dot { width: 12px; height: 12px; margin: 0 auto 16px; border-radius: 50%; background: #EEF1FF;
  animation: pulse 1.4s ease-in-out infinite; }
@keyframes pulse { 50% { opacity: .3; } }
@media (prefers-reduced-motion: reduce) { .dot { animation: none; } }
a { color: #EEF1FF; }
progress { width: 100%; height: 10px; accent-color: #3EE6C4; }
.small { font-size: 14px; opacity: .85; font-variant-numeric: tabular-nums; }
"""
WAIT_SCRIPT = """
(() => {
  const started = __STARTED__, words = __WORDS__;
  let tries = 0, failed = false;
  const ask = () => {
    tries += 1;
    fetch("/healthz", {cache: "no-store"}).then((answer) => answer.json()).then((health) => {
      if (health.started !== started && health.status === "ok") { location.href = words.then; } else { later(); }
    }).catch(later);
  };
  const later = () => {
    if (tries === 150 && !failed) {
      const slow = document.getElementById("slow");
      slow.textContent = words.slow + " ";
      const again = document.createElement("a");
      again.href = words.then;
      again.textContent = words.again;
      slow.append(again);
    }
    setTimeout(ask, 2000);
  };
  setTimeout(ask, 2000);
  if (!words.progress) return;
  // the move as it goes (plan 55): asked once a second while it runs; the restart is the poll of /healthz above
  const clock = (seconds) => {
    const whole = Math.max(0, Math.round(seconds));
    return Math.floor(whole / 60) + ":" + String(whole % 60).padStart(2, "0");
  };
  const number = (value) => value.toLocaleString(document.documentElement.lang);
  let first = null;
  const fail = (sentence) => {
    failed = true;
    document.getElementById("move").hidden = true;
    const said = document.getElementById("move-failed");
    said.textContent = sentence + " ";
    const back = document.createElement("a");
    back.href = words.then;
    back.textContent = words.back;
    said.append(back);
    said.hidden = false;
  };
  const show = (found) => {
    document.getElementById("move").hidden = false;
    const bar = document.getElementById("move-bar");
    bar.max = Math.max(found.total, 1);
    bar.value = found.done;
    document.getElementById("move-says").textContent = found.says + (found.table ? ": " + found.table : "");
    let counts = words.since.replace("{time}", clock(found.seconds));
    if (found.total) {
      counts = words.rows.replace("{done}", number(found.done)).replace("{total}", number(found.total)) + " · " + counts;
      if (first === null && found.done > 0) first = {done: found.done, seconds: found.seconds};
      const spent = first ? found.seconds - first.seconds : 0;
      const rate = spent >= 5 ? (found.done - first.done) / spent : 0;
      if (rate > 0 && found.done < found.total) {
        counts += " · " + words.left.replace("{time}", clock((found.total - found.done) / rate));
      }
    }
    document.getElementById("move-counts").textContent = counts;
  };
  const follow = () => {
    fetch(words.progress, {cache: "no-store", credentials: "same-origin"})
      .then((answer) => answer.ok ? answer.json() : null).then((found) => {
        if (found && found.failed) { fail(found.failed); return; }
        if (found && !found.running) return;  // done: the restart's poll takes the page on
        if (found) show(found);
        setTimeout(follow, 1000);
      }).catch(() => setTimeout(follow, 1000));
  };
  follow();
})();
"""
MOVE_BLOCK = """<div id="move" hidden><progress id="move-bar" max="1" value="0"></progress>
<p id="move-says" role="status"></p><p id="move-counts" class="small"></p></div>
<p id="move-failed" role="alert" hidden></p>"""


def waiting_page(title_key: str, text_key: str, then: str, progress: str | None = None) -> HTMLResponse:
    """The page shown while Flowyard restarts (see the module): it opens `then` once the process
    that answers started after this one, or after five minutes offers to try. With `progress` (the address of a
    database move's state; plan 55) it asks it once a second and shows the move: a bar by rows, the phase and table,
    rows of all, the time since the start and an estimate of the rest; a failure with a link back."""
    nonce = secrets.token_urlsafe(18)
    title, text = html.escape(i18n.translate(title_key)), html.escape(i18n.translate(text_key))
    words = _script_json({"slow": i18n.translate(WAIT_SLOW), "again": i18n.translate(WAIT_AGAIN), "then": then,
                          "progress": progress, "rows": i18n.translate(MOVE_ROWS), "since": i18n.translate(MOVE_SINCE),
                          "left": i18n.translate(MOVE_LEFT), "back": i18n.translate(MOVE_BACK)})
    script = WAIT_SCRIPT.replace("__STARTED__", _script_json(STARTED_AT)).replace("__WORDS__", words)
    body = (f'<!DOCTYPE html>\n<html lang="{html.escape(i18n.current_language())}"><head><meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title} · Flowyard</title>\n'
            '<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">\n'
            f'<style nonce="{nonce}">{WAIT_STYLE}</style></head>\n'
            f'<body><main><div class="dot" aria-hidden="true"></div><h1>{title}</h1><p>{text}</p>\n'
            f'{MOVE_BLOCK if progress else ""}\n<p id="slow" role="status"></p></main>\n'
            f'<script nonce="{nonce}">{script}</script></body></html>')
    return HTMLResponse(body, headers={"Content-Security-Policy": WAIT_POLICY.format(nonce=nonce),
                                       "Cache-Control": "no-store"})


def _restarting(request: Request) -> HTMLResponse:
    return waiting_page(RESTART_TITLE, RESTART_TEXT, "/settings?section=updates#version")


@router.post("/settings/update")
def run_update(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
               db: Session = Depends(get_db)) -> Response:
    if getattr(request.app.state, "restarting", False):  # a second click: the first one restarts it already
        return waiting_page(WAIT_TITLE, WAIT_TEXT, "/")
    result = updates.update(db, request.app.state.settings, actor=user, ip=client_ip(request))
    db.commit()
    if result.message == updates.RUNNING:  # a second click while the first one runs: wait with it
        return waiting_page(WAIT_TITLE, WAIT_TEXT, "/")
    if not result.ok:
        return page.settings_page(request, db, user, "updates",
                                  problems=[Problem(result.message, values=result.values)], status_code=422)
    request.app.state.restarting = True
    restart.schedule(request.app)
    return waiting_page(WAIT_TITLE, WAIT_TEXT, "/")


@router.post("/settings/restart")
def restart_now(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
                db: Session = Depends(get_db)) -> Response:
    if getattr(request.app.state, "restarting", False):
        return _restarting(request)
    if updates.UPDATE_LOCK.locked():  # the restart would cut the update off halfway
        return page.settings_page(request, db, user, "updates", problems=[Problem(updates.RUNNING)], status_code=422)
    audit.record(db, "server.restarted", actor=user, target_type="instance", target_id="server",
                 ip=client_ip(request))
    db.commit()
    request.app.state.restarting = True
    restart.schedule(request.app)
    return _restarting(request)
