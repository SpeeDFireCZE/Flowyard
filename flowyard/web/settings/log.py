# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Log (design of the log and updates, L2, L3, D2, D4; design of admins and the API log,
A1-A4): two logs, chosen at the top as in Jellyscope.

- Application log: the end of a log file with the number of lines and the level to show, the
  masked download of the whole file and of the older ones the rotation put aside, the rotation
  itself, and where else the output goes (the console, the journal, the container's log).
- API log (?log_kind=api): every request made with a key (flowyard.api_log), the newest first, 25
  a page, filtered by the user, the key and the address, its download as text, and how long it is
  kept. The key menu of Settings → API leads here.

The admins of the instance (require_instance_admin); the address is the form: a GET with
log_file, log_lines and log_level, anything it does not know shows the defaults. Secrets are
hidden as the lines are read (flowyard.applog)."""
# Adapted from Jellyscope (jellyscope/web/settings/page.py _section_log, web/settings/tasks.py
# download_log and templates/settings/log.html, same author).
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from sqlalchemy.orm import Session

from ... import api_keys, api_log, applog, i18n, instance_settings, logship
from ...i18n_keys import N_
from ...models import User
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, Problem
from ..overview import DATE, number, relative_time
from . import page

router = APIRouter()

WHOLE_NUMBER = N_("Enter a whole number from {low} to {high}.")
NO_SUCH_LOG = N_("There is no such log here.")


def size_text(size: int) -> str:
    """A file size in whole bytes, KB or MB (1 KB = 1024 bytes)."""
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{round(size / 1024)} KB"
    return f"{round(size / 1024 / 1024)} MB"


def _choice(query: dict[str, str]) -> tuple[str, int, str | None]:
    """The file, the number of lines and the level the address asks for; the defaults for
    anything else."""
    lines_text = query.get("log_lines", "")
    lines = int(lines_text) if lines_text.isascii() and lines_text.isdigit() and len(lines_text) <= 5 else 0
    level = query.get("log_level", "")
    return (query.get("log_file", ""), lines if lines in applog.LINE_CHOICES else applog.DEFAULT_LINES,
            level if level in applog.LEVELS else None)


API_LOG = "/settings?section=log&log_kind=api"


def _api_filters(query: Any) -> dict[str, Any]:
    """The key, the user (an id or api_log.SERVICE_KEYS), the start of the address and the page the
    address asks for; None for anything else."""
    user = query.get("log_user", "")
    ip_prefix = query.get("log_ip", "").strip()[:api_log.MAX_CLIENT_IP]
    return {"key_id": number(query.get("log_key")),
            "owner": api_log.SERVICE_KEYS if user == api_log.SERVICE_KEYS else number(user),
            "ip_prefix": ip_prefix or None, "page": number(query.get("log_page")) or 1}


def _api_address(filters: dict[str, Any], page_number: int) -> str:
    parts = [("log_key", filters["key_id"]), ("log_user", filters["owner"]), ("log_ip", filters["ip_prefix"]),
             ("log_page", page_number if page_number > 1 else None)]
    return API_LOG + "".join(f"&{name}={value}" for name, value in parts if value is not None) + "#api-log"


def _api_log(request: Request, db: Session, user: User) -> dict[str, Any]:
    filters = _api_filters(request.query_params)
    found = api_log.page(db, user, **filters)
    rows = [{"at": f"{i18n.translate_with(DATE, None, year=item.at.year, month=item.at.month, day=item.at.day)} "
                   f"{item.at:%H:%M:%S}",
             "item": item, "status_kind": "ok" if item.status < 400 else "warn" if item.status < 500 else "danger"}
            for item in found.items]
    keys = api_keys.list_all(db, user)
    owners = sorted({(key.owner_id, key.owner_name or "") for key in keys if key.owner_id is not None},
                    key=lambda owner: owner[1].casefold())
    query = "&".join(f"{name}={value}" for name, value in (("log_key", filters["key_id"]), ("log_user", filters["owner"]),
                                                           ("log_ip", filters["ip_prefix"])) if value is not None)
    return {"rows": rows, "found": found, "filters": filters, "api_keys": keys, "owners": owners,
            "service": api_log.SERVICE_KEYS, "download": "/settings/log/api/download" + (f"?{query}" if query else ""),
            "previous": _api_address(filters, found.page - 1) if found.page > 1 else None,
            "next": _api_address(filters, found.page + 1) if found.page < found.pages else None,
            "retention_days": instance_settings.api_log_retention_days(db),
            "retention_range": instance_settings.API_LOG_RETENTION_DAYS_RANGE}


@page.section("log")
def _log(request: Request, db: Session, user: User) -> dict[str, Any]:
    # A refused form of the API log comes back from /settings/log/api/..., which has no query.
    if request.query_params.get("log_kind") == "api" or request.url.path.startswith("/settings/log/api/"):
        return {"log_kind": "api", "api": _api_log(request, db, user)}
    settings = request.app.state.settings
    name, limit, level = _choice(dict(request.query_params))
    files = applog.available_files(settings)
    path = applog.safe_path(settings, name, with_backups=False) if name else None
    if path is None and files:
        path = applog.safe_path(settings, files[0].name, with_backups=False)
    lines, size = [], 0
    if path is not None:
        secrets = applog.known_secrets(db, settings, request.app.state.secret_box)
        try:  # the rotation may rename the file between the listing and the reading
            lines = applog.read_lines(path, limit=limit, level=level, secrets=secrets)
            size = path.stat().st_size
        except FileNotFoundError:
            lines = []
    older = applog.backups(settings, path.name) if path else []
    return {"log_kind": "app",
            "log": {"files": [{"name": file.name, "size": size_text(file.size_bytes)} for file in files],
                    "name": path.name if path else "", "path": str(path or applog.log_dir(settings)),
                    "size": size_text(size) if path else "", "lines": lines, "limit": limit,
                    "level": level or "", "line_choices": applog.LINE_CHOICES, "levels": applog.LEVELS,
                    "backups": [{"name": file.name, "size": size_text(file.size_bytes),
                                 "saved": relative_time(file.saved_at) if file.saved_at else ""} for file in older]},
            "shipping": _shipping(request, db),
            "rotation": {"max_mb": instance_settings.log_max_mb(db), "backups": instance_settings.log_backups(db),
                         "max_mb_range": instance_settings.LOG_MAX_MB_RANGE,
                         "backups_range": instance_settings.LOG_BACKUPS_RANGE}}


def _shipping(request: Request, db: Session) -> dict[str, Any]:
    """Settings → Log → Send the log on (plan 42): the setting (never the secret), how it goes."""
    chosen = logship.load(db)
    shipper = getattr(request.app.state, "logship", None)
    status = shipper.status() if shipper is not None else {}
    zone = instance_settings.time_zone(db)
    return {"chosen": chosen, "kinds": logship.KINDS, "auths": logship.AUTHS, "levels": logship.LEVELS,
            "secret_kept": bool(instance_settings.get_secret(db, logship.SECRET_KEY, request.app.state.secret_box)),
            "status": {**status, "last_sent": status.get("last_sent_at").astimezone(zone).strftime("%Y-%m-%d %H:%M:%S")
                       if status.get("last_sent_at") else ""}}


@router.post("/settings/log/shipping")
def save_shipping(request: Request, _csrf: None = Depends(require_csrf), on: str = Form(""), url: str = Form(""),
                  kind: str = Form(""), index: str = Form(""), auth: str = Form(""), user_name: str = Form("", alias="user"),
                  secret: str = Form(""), level: str = Form(""), user: User = Depends(require_instance_admin),
                  db: Session = Depends(get_db)) -> Response:
    typed = {"on": on, "url": url, "kind": kind, "index": index, "auth": auth, "user": user_name, "secret": secret,
             "level": level}
    try:
        logship.save(db, request.app.state.secret_box, typed, actor=user, ip=client_ip(request))
    except logship.Invalid as refused:
        db.rollback()
        return page.settings_page(request, db, user, "log", status_code=422,
                                  problems=[Problem(message, field=f"shipping-{field}")
                                            for field, message in refused.problems.items()],
                                  form={"shipping": {**typed, "secret": ""}})
    db.commit()
    shipper = getattr(request.app.state, "logship", None)
    if shipper is not None:
        shipper.configure()
    return RedirectResponse("/settings?section=log&saved=log_shipping_saved#shipping", status_code=303)


@router.get("/settings/log/download")
def download(request: Request, file: str = "", _user: User = Depends(require_instance_admin),
             db: Session = Depends(get_db)) -> Response:
    settings = request.app.state.settings
    path = applog.safe_path(settings, file, with_backups=True)
    if path is None:
        return Response(i18n.translate(NO_SUCH_LOG), status_code=404, media_type="text/plain; charset=utf-8")
    secrets = applog.known_secrets(db, settings, request.app.state.secret_box)
    return StreamingResponse(applog.masked_chunks(path, secrets), media_type="text/plain; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{path.name}"',
                                      "Cache-Control": "no-store"})


@router.post("/settings/log/rotation")
def save_rotation(request: Request, _csrf: None = Depends(require_csrf), max_mb: str = Form(""),
                  backups: str = Form(""), user: User = Depends(require_instance_admin),
                  db: Session = Depends(get_db)) -> Response:
    values, problems = {}, []
    for field, text, allowed in (("max_mb", max_mb, instance_settings.LOG_MAX_MB_RANGE),
                                 ("backups", backups, instance_settings.LOG_BACKUPS_RANGE)):
        values[field] = page.whole_number(text, allowed)
        if values[field] is None:
            problems.append(Problem(WHOLE_NUMBER, field=field, values={"low": allowed[0], "high": allowed[1]}))
    if problems:
        return page.settings_page(request, db, user, "log", problems=problems, status_code=422,
                                  form={"max_mb": max_mb, "backups": backups})
    changed = instance_settings.set_log_rotation(db, values["max_mb"], values["backups"], actor=user,
                                                 ip=client_ip(request))
    db.commit()
    applog.apply_rotation(values["max_mb"], values["backups"])
    return RedirectResponse(f"/settings?section=log&saved={'log_rotation_saved' if changed else NOTHING_CHANGED}",
                            status_code=303)


API_COLUMNS = ("time (UTC)", "status", "method", "path", "key", "owner", "client", "duration ms")


def _api_lines(rows: Any) -> Any:
    yield ("\t".join(API_COLUMNS) + "\n").encode()
    for item in rows:
        values = (f"{item.at:%Y-%m-%d %H:%M:%S}", str(item.status), item.method, item.path,
                  item.key_name + ("" if item.key_id is not None else " (revoked)"), item.owner_name or "",
                  item.client_ip or "", str(item.duration_ms))
        yield ("\t".join(value.replace("\t", " ").replace("\n", " ") for value in values) + "\n").encode()


def _api_download(database: Any, user_id: int, filters: dict[str, Any]) -> Any:
    """The lines of the download, read in a session of its own: the request's session is closed
    before a streamed answer is sent."""
    with database.session() as db:
        actor = db.get(User, user_id)
        yield from _api_lines(api_log.every_row(db, actor, **filters))


@router.get("/settings/log/api/download")
def download_api_log(request: Request, user: User = Depends(require_instance_admin)) -> Response:
    filters = _api_filters(request.query_params)
    filters.pop("page")
    return StreamingResponse(_api_download(request.app.state.database, user.id, filters),
                             media_type="text/plain; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="api-log.txt"',
                                      "Cache-Control": "no-store"})


@router.post("/settings/log/api/retention")
def save_api_retention(request: Request, _csrf: None = Depends(require_csrf), log_retention_days: str = Form(""),
                       user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    allowed = instance_settings.API_LOG_RETENTION_DAYS_RANGE
    value = page.whole_number(log_retention_days, allowed)
    if value is None:
        problem = Problem(WHOLE_NUMBER, field="log_retention_days", values={"low": allowed[0], "high": allowed[1]})
        return page.settings_page(request, db, user, "log", problems=[problem], status_code=422,
                                  form={"log_retention_days": log_retention_days})
    changed = instance_settings.set_api_log_retention_days(db, value, actor=user, ip=client_ip(request))
    db.commit()
    return RedirectResponse(f"{API_LOG}&saved={'api_retention_saved' if changed else NOTHING_CHANGED}",
                            status_code=303)
