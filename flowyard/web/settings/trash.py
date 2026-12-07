# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Trash (design of the trash, T4-T7): what was deleted, what goes for good first at the
top, with who deleted it, when, and when it goes for good; Restore and Delete for good (a dialog
asks first); how many days what is deleted stays. The admins of the instance
(flowyard.trash checks it too); every form comes back to the section with a toast."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import trash
from ...i18n_keys import N_
from ...models import User
from ...projects import Invalid, NotFound
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, Problem, problems_of
from ..overview import relative_time
from . import page

router = APIRouter()

WHOLE_NUMBER = N_("Enter a whole number from {low} to {high}.")
KIND_NAMES = {"workflow": N_("Workflow#in the trash"), "project": N_("Project#in the trash")}


@page.section("trash")
def _trash(request: Request, db: Session, user: User) -> dict[str, Any]:
    items = trash.list_trash(db, user)
    return {"trash": {"items": [{"item": item, "kind_name": KIND_NAMES[item.kind],
                                 "deleted": relative_time(item.deleted_at),
                                 "purge_at": f"{item.purge_at:%Y-%m-%d} UTC"} for item in items],
                      "days": trash.retention_days(db), "range": trash.RETENTION_RANGE}}


def _back(code: str) -> Response:
    return RedirectResponse(f"/settings?section=trash&saved={code}", status_code=303)


def _known(kind: str) -> str:
    if kind not in trash.KINDS:
        raise NotFound()
    return kind


@router.post("/settings/trash/{kind}/{item_id}/restore")
def restore(request: Request, kind: str, item_id: int, _csrf: None = Depends(require_csrf),
            user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    try:
        trash.restore(db, user, _known(kind), item_id, ip=client_ip(request))
    except Invalid as refused:
        db.rollback()
        return page.settings_page(request, db, user, "trash", problems=problems_of(refused), status_code=422)
    db.commit()
    return _back("trash_restored")


@router.post("/settings/trash/{kind}/{item_id}/purge")
def purge(request: Request, kind: str, item_id: int, _csrf: None = Depends(require_csrf),
          user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    trash.purge(db, user, _known(kind), item_id, ip=client_ip(request), box=request.app.state.secret_box)
    db.commit()
    return _back("trash_purged")


@router.post("/settings/trash/retention")
def save_retention(request: Request, _csrf: None = Depends(require_csrf), retention_days: str = Form(""),
                   user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    low, high = trash.RETENTION_RANGE
    value = page.whole_number(retention_days, trash.RETENTION_RANGE)
    if value is None:
        problem = Problem(WHOLE_NUMBER, field="retention_days", values={"low": low, "high": high})
        return page.settings_page(request, db, user, "trash", problems=[problem], status_code=422,
                                  form={"retention_days": retention_days})
    changed = trash.set_retention_days(db, user, value, ip=client_ip(request))
    db.commit()
    return _back("trash_retention_saved" if changed else NOTHING_CHANGED)
