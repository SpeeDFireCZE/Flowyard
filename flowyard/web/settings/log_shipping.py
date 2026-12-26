# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Log → Send the log on (plans 42 and 85): the same card at each of the three logs, each with its own setting
(flowyard.logship). The secret is never shown again."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import i18n, instance_settings, logship
from ...models import User
from ...notifications.channels import ChannelFailed
from ...projects import Invalid
from ..base import DB, client_ip, posted_texts, require_csrf, require_instance_admin
from ..forms import Problem, cards, problems_of
from . import page

router = APIRouter()


def context(request: Request, db: Session, name: str) -> dict[str, Any]:
    """What the card shows: the setting, and how the sending goes when it is on."""
    feed = request.app.state.logs.of.get(name)
    return {"name": name, "chosen": logship.load(db, name), "status": _shown(db, feed.status(db)) if feed is not None else None,
            "kinds": cards(logship.KINDS.items()), "auths": cards(logship.AUTHS.items()),
            "every": cards((str(minutes), label) for minutes, label in logship.EVERY.items()),
            "levels": [(level, level) for level in logship.LEVELS],
            "secret_kept": bool(logship.kept_secret(db, request.app.state.secret_box, name))}


def _shown(db: Session, status: dict[str, Any]) -> dict[str, Any]:
    """How the sending goes, its time and its last problem as texts ("" for none)."""
    at, error = status["sent_at"], status["error"]
    return {**status, "sent_at": f"{at.astimezone(instance_settings.time_zone(db)):%Y-%m-%d %H:%M:%S}" if at else "",
            "error": i18n.translate_with(error[0], None, **error[1]) if error else ""}


def _posted(request: Request, db: Session, user: User, name: str, typed: dict[str, str], *, test: bool) -> Response:
    if name not in logship.LOGS:
        raise HTTPException(404)

    def refused(problems: list[Problem]) -> Response:
        return page.refused(request, db, user, "log", problems, form={"shipping": {**typed, "secret": ""}})

    save = logship.test_and_save if test else logship.save
    try:
        save(db, request.app.state.secret_box, name, typed, actor=user, ip=client_ip(request))
    except Invalid as invalid:
        return refused(problems_of(invalid, prefix="shipping-"))
    except ChannelFailed as failed:
        return refused([Problem(failed.key, values=failed.values)])
    request.app.state.logs.keep(db, name)
    said = "log_shipping_tested" if test else "log_shipping_saved"
    return RedirectResponse(f"/settings?section=log&log_kind={name}&saved={said}#shipping", status_code=303)


@router.post("/settings/log/{name}/shipping")
def save_shipping(request: Request, name: str, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
                  db: Session = DB, typed: dict[str, str] = Depends(posted_texts)) -> Response:
    return _posted(request, db, user, name, typed, test=False)


@router.post("/settings/log/{name}/shipping/test")
def test_shipping(request: Request, name: str, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
                  db: Session = DB, typed: dict[str, str] = Depends(posted_texts)) -> Response:
    """One line sent with what is typed; that is saved when it went."""
    return _posted(request, db, user, name, typed, test=True)
