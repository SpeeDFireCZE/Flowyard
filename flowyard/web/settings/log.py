# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Log (design of the log and updates, L2, L3, D2, D4; design of admins and the API log,
A1-A4): three logs, chosen at the top as in Jellyscope.

- Application log: the end of a log file with the number of lines and the level to show, the
  masked download of the whole file, and where else the output goes (the console, the journal, the container's log).
- API log (?log_kind=api): every request made with a key (flowyard.api_log), the newest first, 25
  a page, filtered by the user, the key and the address, and its download as text. The key menu of Settings → API
  leads here.
- Audit log (?log_kind=audit): what people did (audit_log.py beside this module; kept_logs.py: what its page shares with
  the API log's).

Each has the cards Rotation, with the older logs (log_rotation.py), and Send the log on (log_shipping.py).

The admins of the instance (require_instance_admin); the address is the form: a GET with
log_file, log_lines and log_level, anything it does not know shows the defaults. Secrets are
hidden as the lines are read (flowyard.applog)."""
# Adapted from Jellyscope (jellyscope/web/settings/page.py _section_log, web/settings/tasks.py
# download_log and templates/settings/log.html, same author).
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import api_keys, api_log, applog, i18n, logship
from ...models import User
from ...whole_numbers import whole
from ..base import require_instance_admin
from ..overview import DATE, number
from . import audit_log, kept_logs, log_rotation, log_shipping, page

router = APIRouter()


def _choice(query: dict[str, str]) -> tuple[str, int, str | None]:
    """The file, the number of lines and the level the address asks for; the defaults for
    anything else."""
    lines = whole(query.get("log_lines"), 1, max(applog.LINE_CHOICES))
    level = query.get("log_level", "")
    return (query.get("log_file", ""), lines if lines in applog.LINE_CHOICES else applog.DEFAULT_LINES,
            level if level in applog.LEVELS else None)


def _api_filters(query: Any) -> dict[str, Any]:
    """The key, the user (an id or api_log.SERVICE_KEYS), the start of the address and the page the
    address asks for; None for anything else."""
    user = query.get("log_user", "")
    ip_prefix = kept_logs.typed(query, "log_ip", api_log.MAX_CLIENT_IP)
    return {"key_id": number(query.get("log_key")),
            "owner": api_log.SERVICE_KEYS if user == api_log.SERVICE_KEYS else number(user),
            "ip_prefix": ip_prefix or None, "page": number(query.get("log_page")) or 1}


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
    asked = {"log_key": filters["key_id"], "log_user": filters["owner"], "log_ip": filters["ip_prefix"]}
    return {"api": {"rows": rows, "found": found, "filters": filters, "api_keys": keys, "owners": owners,
                    "service": api_log.SERVICE_KEYS, **kept_logs.links("api", asked, found)}}


def _application_log(request: Request, db: Session, _user: User) -> dict[str, Any]:
    settings = request.app.state.settings
    name, limit, level = _choice(dict(request.query_params))
    files = applog.available_files(settings)
    path = applog.safe_path(settings, name, with_backups=False)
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
    return {"log": {"files": [{"name": file.name, "size": page.size_text(file.size_bytes)} for file in files],
                    "name": path.name if path else "", "path": str(path or applog.log_dir(settings)),
                    "size": page.size_text(size) if path else "", "lines": lines, "limit": limit,
                    "level": level or "", "line_choices": applog.LINE_CHOICES, "levels": applog.LEVELS}}


@page.section("log")
def _log(request: Request, db: Session, user: User) -> dict[str, Any]:
    # A refused form comes back from /settings/log/<which>/..., which has no query
    refused = request.url.path.removeprefix("/settings/log/").split("/")[0]
    asked = refused if refused in logship.LOGS else request.query_params.get("log_kind")
    which = asked if asked in logship.LOGS else "app"
    shown = {"app": _application_log, "api": _api_log, "audit": audit_log.context}[which](request, db, user)
    return {"log_kind": which, "shipping": log_shipping.context(request, db, which), **shown,
            **log_rotation.context(request, db, which, shown["log"]["name"] if which == "app" else "")}


@router.get("/settings/log/api/download")
def download_api_log(request: Request, user: User = Depends(require_instance_admin)) -> Response:
    filters = _api_filters(request.query_params)
    filters.pop("page")

    def lines(db: Session) -> Iterator[tuple[str, ...]]:
        return map(api_log.line_of, api_log.every_row(db, db.get(User, user.id), **filters))

    return kept_logs.download(request, "api", api_log.COLUMNS, lines)
