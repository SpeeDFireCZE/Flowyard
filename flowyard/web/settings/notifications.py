# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Notifications (plan 31; spec 2026-12-04 tasks and notifications, §3–4), for the admins of the instance:
the channels the instance's notifications go through, each with Send a test."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import watch
from ...models import User
from ...notifications import channels, events
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import Problem
from . import page

router = APIRouter()


@page.section("notifications")
def notifications_context(_request: Request, db: Session, _user: User) -> dict[str, Any]:
    limits = watch.thresholds(db)
    return {"channels": channels.view(db), "priorities": list(channels.PRIORITIES),
            "events": [{"name": name, "label": one.label, "on": events.is_on(db, name),
                        "texts": events.texts(db, name), "variables": one.variables,
                        "limits": [(field, label, hint, watch.shown(limits[field]))  # plan 55
                                   for field, label, hint, *_range in watch.FIELDS.get(name, ())]}
                       for name, one in events.EVENTS.items()]}


def _back(saved: str) -> RedirectResponse:
    return RedirectResponse(f"/settings?section=notifications&saved={saved}", status_code=303)


def _channel(channel: str) -> str:
    if channel not in channels.CHANNELS:
        raise HTTPException(404)
    return channel


@router.post("/settings/notifications/{channel}")
def save_channel(request: Request, channel: str, _csrf: None = Depends(require_csrf), on: str = Form(""),
                 to: str = Form(""), token: str = Form(""), chat_id: str = Form(""), webhook_url: str = Form(""),
                 server: str = Form(""), topic: str = Form(""), priority: str = Form("default"),
                 forget_token: str = Form(""), user: User = Depends(require_instance_admin),
                 db: Session = Depends(get_db)) -> Response:
    _channel(channel)
    typed = {"on": on, "to": to, "token": token, "chat_id": chat_id, "webhook_url": webhook_url, "server": server,
             "topic": topic, "priority": priority, "forget_token": forget_token}
    try:
        channels.save(db, request.app.state.secret_box, channel, typed, actor=user, ip=client_ip(request))
    except channels.ChannelsInvalid as refused:
        db.rollback()
        kept = {key: value for key, value in typed.items() if (channel, key) not in channels.SECRETS}
        return page.settings_page(request, db, user, "notifications", status_code=422,
                                  problems=[Problem(message, field=f"{channel}-{field}", values=values)
                                            for field, (message, values) in refused.problems.items()],
                                  form={"channel": channel, **kept})
    db.commit()
    return _back("notification_channel_saved")


@router.post("/settings/notifications/{channel}/test")
def test_channel(request: Request, channel: str, _csrf: None = Depends(require_csrf),
                 user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    _channel(channel)
    try:
        channels.send_test(db, request.app.state.secret_box, channel, actor=user, ip=client_ip(request))
    except channels.ChannelFailed as failed:
        db.rollback()
        return page.settings_page(request, db, user, "notifications", status_code=422,
                                  problems=[Problem(failed.key, values=failed.values)])
    db.commit()
    return _back("notification_test_sent")


def _event(name: str) -> str:
    if name not in events.EVENTS:
        raise HTTPException(404)
    return name


@router.post("/settings/notifications/events/{name}")
def save_event(request: Request, name: str, _csrf: None = Depends(require_csrf), on: str = Form(""),
               failed_title: str = Form(""), failed_text: str = Form(""), recovered_title: str = Form(""),
               recovered_text: str = Form(""), disk_percent: str | None = Form(None),
               disk_gb: str | None = Form(None), db_seconds: str | None = Form(None),
               db_probes: str | None = Form(None), user: User = Depends(require_instance_admin),
               db: Session = Depends(get_db)) -> Response:
    """An event on or off, its texts (one left empty: the default) and, for a full disk and a slow database, its
    limits (plan 55)."""
    _event(name)
    typed = {"failed_title": failed_title, "failed_text": failed_text, "recovered_title": recovered_title,
             "recovered_text": recovered_text}
    limits = {"disk_percent": disk_percent, "disk_gb": disk_gb, "db_seconds": db_seconds, "db_probes": db_probes}
    try:
        watch.save_thresholds(db, name, limits, actor=user, ip=client_ip(request))
        events.save_texts(db, name, typed, actor=user, ip=client_ip(request))
    except (events.TextsInvalid, watch.ThresholdsInvalid) as refused:
        db.rollback()
        return page.settings_page(request, db, user, "notifications", status_code=422,
                                  problems=[Problem(message, field=f"{name}-{field}", values=values)
                                            for field, (message, values) in refused.problems.items()],
                                  form={"event": name, **typed, **{key: value or "" for key, value in limits.items()}})
    events.set_on(db, name, on == "1", actor=user, ip=client_ip(request))
    db.commit()
    return _back("notification_event_saved")


@router.post("/settings/notifications/events/{name}/reset")
def reset_event(request: Request, name: str, _csrf: None = Depends(require_csrf),
                user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    events.reset_texts(db, _event(name), actor=user, ip=client_ip(request))
    db.commit()
    return _back("notification_texts_reset")
