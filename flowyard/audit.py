# SPDX-License-Identifier: AGPL-3.0-or-later
"""Append-only audit events.

Callers record an event in the same session (and so the same transaction) as the change
it describes: if the change is rolled back, so is the event. Only the refused sign-ins
go after a while (prune_sign_ins); the others stay until the log rotates (log_rotation.py), so nothing of Flowyard may ask
them how things are. Details never contain secrets: a detail key that looks like one is a programming error and raises."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from . import strict_json
from .models import AuditEvent, User

REFUSED_SIGN_INS = ("user.login_failed", "user.login_throttled", "user.sign_in_refused")
SIGN_IN_DAYS = timedelta(days=90)
SECRET_MARKERS = ("password", "secret", "token", "key", "cookie", "authorization")


PASSWORD_IN_ADDRESS = re.compile(r"(://[^:@/?#\s]*:)[^@/?#\s]+(?=@)")


def _checked(value: Any, path: str = "details") -> Any:
    """The details as they are kept: without the password an address may have before its host, and with no half of a
    character, which no page could show."""
    if isinstance(value, dict):
        for key in value:
            if any(marker in str(key).lower() for marker in SECRET_MARKERS):
                raise ValueError(f"audit {path} must not contain {key!r} (looks like a secret)")
        return {key: _checked(inner, f"{path}.{key}") for key, inner in value.items()}
    if isinstance(value, (list, tuple)):
        return [_checked(inner, path) for inner in value]
    return PASSWORD_IN_ADDRESS.sub(r"\1***", strict_json.whole(value)) if isinstance(value, str) else value


def record(db: Session, action: str, *, actor: User | None = None, actor_email: str | None = None,
           target_type: str | None = None, target_id: str | int | None = None,
           details: dict[str, Any] | None = None, ip: str | None = None) -> None:
    """Add an event to the session. `actor_email` names who acted when there is no
    User (e.g. a failed sign-in with an unknown address)."""
    db.add(AuditEvent(
        action=action,
        actor_id=actor.id if actor is not None else None,
        actor_email=actor.email if actor is not None else actor_email,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        details=_checked(details or {}),
        ip=ip[:64] if ip else None,
    ))


def prune_sign_ins(db: Session, now: datetime) -> None:
    """Delete the refused sign-ins older than SIGN_IN_DAYS: strangers write them, as many as they like. Everything else
    stays."""
    db.execute(delete(AuditEvent).where(AuditEvent.action.in_(REFUSED_SIGN_INS), AuditEvent.at < now - SIGN_IN_DAYS)
               .execution_options(synchronize_session=False))
