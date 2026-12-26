# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Log → Audit log (plan 84): what people did, the newest first, 25 a page, filtered by who, what, from where and
when, and its download as text. The address is the form, as of the other two logs."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import applog, audit_log, audit_words, instance_settings
from ...audit_log import Filters
from ...models import User
from ..base import require_instance_admin
from ..overview import number
from ..runs import moment_text
from . import kept_logs

router = APIRouter()
MAX_WHO, MAX_IP = 200, 64


def _day(text: str) -> date | None:
    """A day of the calendar; none at its two ends, which are no days of every time zone."""
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return None
    return day if date.min.year < day.year < date.max.year else None


def _filters(query: Any) -> Filters:
    """What the address asks for; nothing for what it does not know."""
    area = query.get("log_area", "")
    return Filters(who=kept_logs.typed(query, "log_who", MAX_WHO), area=area if area in audit_words.AREAS else "",
                   ip=kept_logs.typed(query, "log_ip", MAX_IP), since=_day(query.get("log_since", "")),
                   until=_day(query.get("log_until", "")))


def context(request: Request, db: Session, user: User) -> dict[str, Any]:
    """What the section Log gives its template for this log."""
    filters, zone, mask = _filters(request.query_params), instance_settings.time_zone(db), _mask(request, db)
    found = audit_log.page(db, user, filters, zone, page=number(request.query_params.get("log_page")) or 1)
    asked = {"log_who": filters.who, "log_area": filters.area, "log_ip": filters.ip, "log_since": filters.since,
             "log_until": filters.until}
    return {"audit": {
        "rows": [{"at": moment_text(one.row.at, zone), "what": audit_log.words_of(one.row.action),
                  "details": [mask(said) for said in audit_log.details_of(one.details)], "event": one} for one in found.items],
        "found": found, "filters": filters, "filtered": filters != Filters(), "areas": audit_words.AREAS, "zone": str(zone),
        **kept_logs.links("audit", asked, found)}}


def _mask(request: Request, db: Session) -> Callable[[str], str]:
    state = request.app.state
    return applog.masker(applog.known_secrets(db, state.settings, state.secret_box))


@router.get("/settings/log/audit/download")
def download(request: Request, user: User = Depends(require_instance_admin)) -> Response:
    filters = _filters(request.query_params)

    def lines(db: Session) -> Iterator[tuple[str, ...]]:
        mask = _mask(request, db)
        for event in audit_log.every_event(db, db.get(User, user.id), filters, instance_settings.time_zone(db)):
            yield audit_log.line_of(event, mask)

    return kept_logs.download(request, "audit", audit_log.COLUMNS, lines)
