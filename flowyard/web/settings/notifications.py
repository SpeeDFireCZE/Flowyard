# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Notifications (plan 31; spec 2026-12-04 tasks and notifications, §3–4), for the admins of the instance:
the channels the instance's notifications go through, each with Test and save."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import i18n, watch
from ...models import User
from ...nodes.services.notify import PRIORITY_NAMES
from ...notifications import channels, events
from ...projects import Invalid
from ..base import DB, client_ip, require_csrf, require_instance_admin
from ..forms import Problem, problems_of
from . import page

router = APIRouter()


@page.section("notifications")
def notifications_context(_request: Request, db: Session, _user: User) -> dict[str, Any]:
    limits = watch.thresholds(db)
    return {"channels": channels.view(db),
            "priorities": [(value, i18n.translate(label)) for value, label in PRIORITY_NAMES.items()],
            "events": [{"name": name, "label": one.label, "on": events.is_on(db, name),
                        "texts": events.texts(db, name), "variables": one.variables,
                        "limits": [(field, label, hint, watch.shown(limits[field]))  # plan 55
                                   for field, label, hint, *_range in watch.FIELDS.get(name, ())]}
                       for name, one in events.EVENTS.items()]}


def _known(name: str, names: Any) -> None:
    if name not in names:
        raise HTTPException(404)


def _typed(on: str = Form(""), to: str = Form(""), token: str = Form(""), chat_id: str = Form(""),
           webhook_url: str = Form(""), server: str = Form(""), topic: str = Form(""), priority: str = Form("default"),
           forget_token: str = Form("")) -> dict[str, str]:
    return {"on": on, "to": to, "token": token, "chat_id": chat_id, "webhook_url": webhook_url, "server": server,
            "topic": topic, "priority": priority, "forget_token": forget_token}


def _refused(request: Request, db: Session, user: User, channel: str, typed: dict[str, str],
             problems: list[Problem]) -> Response:
    """The page with what was typed, but for the secrets."""
    kept = {key: value for key, value in typed.items() if (channel, key) not in channels.SECRETS}
    return page.refused(request, db, user, "notifications", problems, form={"channel": channel, **kept})


@router.post("/settings/notifications/{channel}")
def save_channel(request: Request, channel: str, _csrf: None = Depends(require_csrf), typed: dict = Depends(_typed),
                 user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    _known(channel, channels.CHANNELS)
    try:
        channels.save(db, request.app.state.secret_box, channel, typed, actor=user, ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, channel, typed, problems_of(refused, prefix=f"{channel}-"))
    db.commit()
    return page.back("notifications", "notification_channel_saved")


@router.post("/settings/notifications/{channel}/test")
def test_channel(request: Request, channel: str, _csrf: None = Depends(require_csrf), typed: dict = Depends(_typed),
                 whole: str = Form("", alias="typed"), user: User = Depends(require_instance_admin),
                 db: Session = DB) -> Response:
    """A test with what is typed; when it goes out, that is saved. The button of a page open since 1.2.2 sends nothing of
    the channel (and Discord went off): it is tried as it is kept."""
    _known(channel, channels.CHANNELS)
    if whole != "1":
        kept = channels.view(db)[channel]
        typed = {**typed, **{field: value for field, value in kept.items() if value}, "on": "1" if kept["on"] else ""}
    try:
        channels.test_and_save(db, request.app.state.secret_box, channel, typed, actor=user, ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, channel, typed, problems_of(refused, prefix=f"{channel}-"))
    except channels.ChannelFailed as failed:
        return _refused(request, db, user, channel, typed, [Problem(failed.key, values=failed.values)])
    db.commit()
    return page.back("notifications", "notification_test_sent")


@router.post("/settings/notifications/events/{name}")
def save_event(request: Request, name: str, _csrf: None = Depends(require_csrf), on: str = Form(""),
               failed_title: str = Form(""), failed_text: str = Form(""), recovered_title: str = Form(""),
               recovered_text: str = Form(""), disk_percent: str | None = Form(None),
               disk_gb: str | None = Form(None), db_seconds: str | None = Form(None),
               db_probes: str | None = Form(None), user: User = Depends(require_instance_admin),
               db: Session = DB) -> Response:
    """An event on or off, its texts (one left empty: the default) and, for a full disk and a slow database, its
    limits (plan 55)."""
    _known(name, events.EVENTS)
    typed = {"failed_title": failed_title, "failed_text": failed_text, "recovered_title": recovered_title,
             "recovered_text": recovered_text}
    limits = {"disk_percent": disk_percent, "disk_gb": disk_gb, "db_seconds": db_seconds, "db_probes": db_probes}
    try:
        watch.save_thresholds(db, name, limits, actor=user, ip=client_ip(request))
        events.save_texts(db, name, typed, actor=user, ip=client_ip(request))
    except Invalid as refused:
        return page.refused(request, db, user, "notifications", problems_of(refused, prefix=f"{name}-"),
                            form={"event": name, "on": on, **typed, **{key: value or "" for key, value in limits.items()}})
    events.set_on(db, name, on == "1", actor=user, ip=client_ip(request))
    db.commit()
    return page.back("notifications", "notification_event_saved")


@router.post("/settings/notifications/events/{name}/reset")
def reset_event(request: Request, name: str, _csrf: None = Depends(require_csrf),
                user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    _known(name, events.EVENTS)
    events.reset_texts(db, name, actor=user, ip=client_ip(request))
    db.commit()
    return page.back("notifications", "notification_texts_reset")
