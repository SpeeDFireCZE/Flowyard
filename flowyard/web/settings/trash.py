# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Trash (design of the trash, T4-T7): what was deleted, what goes for good first at the
top, with who deleted it, when, and when it goes for good; Restore and Delete for good (a dialog
asks first); how many days what is deleted stays. The admins of the instance
(flowyard.trash checks it too); every form comes back to the section with a toast."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import instance_settings, trash
from ...i18n_keys import N_
from ...models import User
from ...projects import Invalid
from ...whole_numbers import whole
from ..base import DB, client_ip, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, no_whole_number, problems_of
from ..overview import relative_time
from . import page

router = APIRouter()

KIND_NAMES = {"workflow": N_("Workflow#in the trash"), "project": N_("Project#in the trash")}


@page.section("trash")
def _trash(request: Request, db: Session, user: User) -> dict[str, Any]:
    items, zone = trash.list_trash(db, user), instance_settings.time_zone(db)
    return {"trash": {"items": [{"item": item, "kind_name": KIND_NAMES[item.kind],
                                 "deleted": relative_time(item.deleted_at, zone),
                                 "purge_at": f"{item.purge_at.astimezone(zone):%Y-%m-%d}"} for item in items],
                      "days": trash.retention_days(db), "range": trash.RETENTION_RANGE}}


@router.post("/settings/trash/{kind}/{item_id}/restore")
def restore(request: Request, kind: str, item_id: int, _csrf: None = Depends(require_csrf),
            user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    try:
        trash.restore(db, user, kind, item_id, ip=client_ip(request))
    except Invalid as refused:
        return page.refused(request, db, user, "trash", problems_of(refused))
    db.commit()
    return page.back("trash", "trash_restored")


@router.post("/settings/trash/{kind}/{item_id}/purge")
def purge(request: Request, kind: str, item_id: int, _csrf: None = Depends(require_csrf),
          user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    trash.purge(db, user, kind, item_id, ip=client_ip(request), box=request.app.state.secret_box)
    db.commit()
    return page.back("trash", "trash_purged")


@router.post("/settings/trash/retention")
def save_retention(request: Request, _csrf: None = Depends(require_csrf), retention_days: str = Form(""),
                   user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    value = whole(retention_days, *trash.RETENTION_RANGE)
    if value is None:
        return page.refused(request, db, user, "trash", [no_whole_number("retention_days", trash.RETENTION_RANGE)],
                            form={"retention_days": retention_days})
    changed = trash.set_retention_days(db, user, value, ip=client_ip(request))
    db.commit()
    return page.back("trash", "trash_retention_saved" if changed else NOTHING_CHANGED)
