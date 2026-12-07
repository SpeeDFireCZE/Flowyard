# SPDX-License-Identifier: AGPL-3.0-or-later
"""Append-only audit events.

Callers record an event in the same session (and so the same transaction) as the change
it describes: if the change is rolled back, so is the event. Details never contain
secrets: a detail key that looks like one is a programming error and raises."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from .models import AuditEvent, User

SECRET_MARKERS = ("password", "secret", "token", "key", "cookie", "authorization")


def _check_details(value: Any, path: str = "details") -> None:
    if isinstance(value, dict):
        for key, inner in value.items():
            lowered = str(key).lower()
            if any(marker in lowered for marker in SECRET_MARKERS):
                raise ValueError(f"audit {path} must not contain {key!r} (looks like a secret)")
            _check_details(inner, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for inner in value:
            _check_details(inner, path)


def record(db: Session, action: str, *, actor: User | None = None, actor_email: str | None = None,
           target_type: str | None = None, target_id: str | int | None = None,
           details: dict[str, Any] | None = None, ip: str | None = None,
           request_id: str | None = None) -> AuditEvent:
    """Add an event to the session. `actor_email` names who acted when there is no
    User (e.g. a failed sign-in with an unknown address)."""
    _check_details(details or {})
    event = AuditEvent(
        action=action,
        actor_id=actor.id if actor is not None else None,
        actor_email=actor.email if actor is not None else actor_email,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        details=details or {},
        ip=ip[:64] if ip else None,
        request_id=request_id,
    )
    db.add(event)
    return event
