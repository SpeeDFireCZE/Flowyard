# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → interface: the default language of the instance, for every request without a
language of its own (English while nobody chose one). There is no empty choice: an empty or
unknown language is refused."""
from __future__ import annotations

from typing import Any
from zoneinfo import available_timezones

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import instance_settings
from ...i18n_keys import N_
from ...models import User
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import Problem
from . import page

router = APIRouter()
UNKNOWN_TIME_ZONE = N_("Unknown time zone: write it as Region/City, e.g. Europe/Prague.")


@page.section("interface")
def interface_context(_request: Request, db: Session, _user: User) -> dict[str, Any]:
    # Nothing stored: the instance is in English, so the card checks English.
    return {"default_language": instance_settings.instance_language(db),
            "time_zone": str(instance_settings.time_zone(db)),
            "sidebar": instance_settings.sidebar_default(db),  # plan 51
            "time_zones": sorted(available_timezones())}


@router.post("/settings/interface")
def save_interface(request: Request, _csrf: None = Depends(require_csrf), default_language: str = Form(""),
                   user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    try:
        instance_settings.set_default_language(db, default_language, actor=user, ip=client_ip(request))
    except ValueError:
        return page.settings_page(request, db, user, "interface", status_code=422,
                                  problems=[Problem(N_("Unknown language."), field="default_language")])
    db.commit()
    return RedirectResponse("/settings?saved=interface", status_code=303)


@router.post("/settings/interface/sidebar")
def save_sidebar(request: Request, _csrf: None = Depends(require_csrf), sidebar: str = Form(""),
                 user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    """The side panel of everybody without a choice of their own (plan 51)."""
    try:
        instance_settings.set_sidebar_default(db, sidebar, actor=user, ip=client_ip(request))
    except ValueError:
        return page.settings_page(request, db, user, "interface", status_code=422,
                                  problems=[Problem(N_("Choose how the side panel looks."), field="sidebar")])
    db.commit()
    return RedirectResponse("/settings?section=interface&saved=sidebar", status_code=303)


@router.post("/settings/interface/time-zone")
def save_time_zone(request: Request, _csrf: None = Depends(require_csrf), time_zone: str = Form(""),
                   user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    """The instance's time zone (design of runs, B9): the times of the step Schedule and the days of
    insights."""
    try:
        instance_settings.set_time_zone(db, time_zone, actor=user, ip=client_ip(request))
    except ValueError:
        return page.settings_page(request, db, user, "interface", status_code=422,
                                  problems=[Problem(UNKNOWN_TIME_ZONE, field="time_zone")],
                                  form={"time_zone": time_zone})  # what was typed (review of plan 13, M8)
    db.commit()
    return RedirectResponse("/settings?section=interface&saved=time_zone_saved", status_code=303)
