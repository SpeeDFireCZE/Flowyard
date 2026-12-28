# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Files (plan 90; the owner, 27. 12. 2026), for the admins of the instance: how much room the files of runs take, a
list of them, the largest, the oldest or the longest unused first, and deleting them, the chosen ones or all nobody has
worked with for so many days, after a question that counts them. Cleaning only: nothing here opens a file, downloads one or
leads to its run."""
from __future__ import annotations

import shutil
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import audit, i18n, instance_settings
from ...i18n_keys import N_, Nn_
from ...models import User, utcnow
from ...runs import file_cleaning
from ...whole_numbers import whole
from ..base import DB, client_ip, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, Problem, no_whole_number
from ..overview import number, relative_time
from . import page

router = APIRouter()

PAGE = 50
MOST_CHOSEN = 1000
UNUSED_DAYS = 30  # offered
ORDERS = {"largest": N_("The largest first"), "oldest": N_("The oldest first"), "unused": N_("The longest unused first")}
NOTHING_CHOSEN = N_("Choose the files first.")
NOTHING_TO_DELETE = N_("There is nothing to delete.")
DELETE_CHOSEN = Nn_("Delete {count} file ({size})?")
DELETE_UNUSED = Nn_("Delete {count} file ({size}) nobody has worked with for {days}?")


def _place(request: Request) -> tuple[str, int]:
    """Where in the list the request is: the order and the page. Its forms say it in their address, so the question and what
    comes after it stay there."""
    order = request.query_params.get("order")
    return order if order in ORDERS else "largest", number(request.query_params.get("page")) or 1


def _query(order: str, page_number: int, **more: str) -> str:
    return urlencode({**({"order": order} if order != "largest" else {}), **({"page": page_number} if page_number > 1 else {}), **more})


@page.section("files")
def files_context(request: Request, db: Session, _user: User) -> dict[str, Any]:
    order, wanted = _place(request)
    found = file_cleaning.listed(db, order, wanted, PAGE)
    zone, now = instance_settings.time_zone(db), utcnow()
    place = _query(order, found.page)

    def at(page_number: int) -> str:
        return "/settings?" + urlencode({"section": "files", "order": order, "page": page_number})

    def row(one: Any) -> dict[str, Any]:
        return {"id": one.id, "name": one.name, "mime": one.mime, "size": page.size_text(one.size),
                "workflow": one.workflow, "trashed": one.trashed, "run": one.execution_id, "may_go": one.may_go,
                "came": relative_time(one.created_at, zone, now),
                "used": relative_time(one.last_used_at, zone, now) if one.last_used_at else None}

    return {"cleaning": {
        "rows": [row(one) for one in found.items], "page": found,
        "previous": at(found.page - 1) if found.page > 1 else None,
        "next": at(found.page + 1) if found.page < found.pages else None,
        "place": f"?{place}" if place else "", "order": order,
        "orders": [(key, i18n.translate(label)) for key, label in ORDERS.items()],
        "count": found.total, "size": page.size_text(found.size), "free": _free(request),
        "run_days": instance_settings.run_keep_days(db), "days": UNUSED_DAYS, "range": file_cleaning.DAYS_RANGE}}


def _free(request: Request) -> str | None:
    """The room left on the disk the files are on."""
    folder = request.app.state.files.root
    try:
        return page.size_text(shutil.disk_usage(folder if folder.exists() else folder.parent).free)
    except OSError:
        return None


def _asked(request: Request, db: Session, user: User, title: str, action: str, sent: list[tuple[str, str]], **typed: Any) -> Response:
    """The page with the question open: what goes, counted, and what the answer sends; `typed`: what the page's own forms keep."""
    return page.settings_page(request, db, user, "files", open_form="delete-files",
                              form={"question": {"title": title, "action": action, "sent": sent}, **typed})


def _done(request: Request, db: Session, user: User, gone: file_cleaning.Count, **how: Any) -> Response:
    count, size = gone
    if count:
        audit.record(db, "files.deleted", actor=user, ip=client_ip(request), details={"files": count, "bytes": size, **how})
        db.commit()
    place = _query(*_place(request), saved="files_deleted" if count else NOTHING_CHANGED)
    return RedirectResponse(f"/settings?section=files&{place}", status_code=303)


@router.post("/settings/files/delete")
def delete_chosen(request: Request, _csrf: None = Depends(require_csrf), file: list[str] = Form([]), sure: str = Form(""),
                  user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    chosen = [one for one in dict.fromkeys(file) if one.isascii() and one.isprintable() and 0 < len(one) <= 32][:MOST_CHOSEN]
    if not chosen:
        return page.refused(request, db, user, "files", [Problem(NOTHING_CHOSEN if not file else NOTHING_TO_DELETE)])
    database, files = request.app.state.database, request.app.state.files
    if sure == "1":
        db.commit()  # nothing held while the disk works
        return _done(request, db, user, file_cleaning.delete_chosen(database, files, chosen, utcnow()))
    count, size = file_cleaning.chosen(database, chosen)
    if not count:
        return page.refused(request, db, user, "files", [Problem(NOTHING_TO_DELETE)])
    title = i18n.translate_plural(DELETE_CHOSEN, count, None, size=page.size_text(size))
    return _asked(request, db, user, title, "/settings/files/delete", [("file", one) for one in chosen], chosen=set(chosen))


@router.post("/settings/files/delete-unused")
def delete_unused(request: Request, _csrf: None = Depends(require_csrf), days: str = Form(""), sure: str = Form(""),
                  user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    """All that nobody has worked with for so many days."""
    wanted = whole(days, *file_cleaning.DAYS_RANGE)
    if wanted is None:
        return page.refused(request, db, user, "files", [no_whole_number("days", file_cleaning.DAYS_RANGE)], form={"days": days})
    database, files = request.app.state.database, request.app.state.files
    if sure == "1":
        db.commit()
        return _done(request, db, user, file_cleaning.delete_unused(database, files, wanted, utcnow()), unused_days=wanted)
    count, size = file_cleaning.unused(database, wanted, utcnow())
    if not count:
        return page.refused(request, db, user, "files", [Problem(NOTHING_TO_DELETE)], form={"days": days})
    title = i18n.translate_plural(DELETE_UNUSED, count, None, size=page.size_text(size),
                                  days=i18n.translate_plural(Nn_("{count} day#a length of time"), wanted))
    return _asked(request, db, user, title, "/settings/files/delete-unused", [("days", str(wanted))], days=str(wanted))
