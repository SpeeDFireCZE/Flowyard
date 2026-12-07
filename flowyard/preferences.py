# SPDX-License-Identifier: AGPL-3.0-or-later
"""An account's own choices of the interface (plan 51), kept in user_preferences: the side panel folded or expanded,
None for as the instance has it (instance_settings.sidebar_default); motion on or off, None for as the system asks;
the background lively or calm, None for as the page has it (the owner, 7. 12.; templates/_look.html)."""
from __future__ import annotations

from sqlalchemy.orm import Session

from . import audit, instance_settings
from .models import User, UserPreference


MOTIONS = ("on", "off")
BACKDROPS = ("lively", "calm")


def _of(db: Session, user: User, column: str, allowed: tuple[str, ...]) -> str | None:
    found = db.get(UserPreference, user.id)
    value = getattr(found, column) if found is not None else None
    return value if value in allowed else None


def _set(db: Session, user: User, column: str, allowed: tuple[str, ...], value: str | None, ip: str | None,
         event: str) -> None:
    """The account's own choice of `column` (None: the default); the same choice again writes nothing."""
    if value is not None and value not in allowed:
        raise ValueError(f"unknown {column} {value!r}")
    previous = _of(db, user, column, allowed)
    if previous == value:
        return
    found = db.get(UserPreference, user.id)
    if found is None:
        db.add(UserPreference(user_id=user.id, **{column: value}))
    else:
        setattr(found, column, value)
    db.flush()
    audit.record(db, event, actor=user, target_type="user", target_id=user.id,
                 details={"from": previous, "to": value}, ip=ip)


def sidebar_of(db: Session, user: User) -> str | None:
    return _of(db, user, "sidebar", instance_settings.SIDEBARS)


def effective_sidebar(db: Session, user: User) -> str:
    return sidebar_of(db, user) or instance_settings.sidebar_default(db)


def set_sidebar(db: Session, user: User, value: str | None, *, ip: str | None) -> None:
    """The account's own side panel (None: as the instance)."""
    _set(db, user, "sidebar", instance_settings.SIDEBARS, value, ip, "user.sidebar_changed")


def motion_of(db: Session, user: User) -> str | None:
    return _of(db, user, "motion", MOTIONS)


def set_motion(db: Session, user: User, value: str | None, *, ip: str | None) -> None:
    """Motion on or off for this account (None: as the system asks)."""
    _set(db, user, "motion", MOTIONS, value, ip, "user.motion_changed")


def backdrop_of(db: Session, user: User) -> str | None:
    return _of(db, user, "backdrop", BACKDROPS)


def set_backdrop(db: Session, user: User, value: str | None, *, ip: str | None) -> None:
    """The background lively or calm on every page for this account (None: as the page has it)."""
    _set(db, user, "backdrop", BACKDROPS, value, ip, "user.backdrop_changed")


def look_of(db: Session, user: User) -> dict[str, str | None]:
    """What the pages need of the account's choices (the viewer, templates/base.html and _look.html)."""
    return {"sidebar": effective_sidebar(db, user), "motion": motion_of(db, user), "backdrop": backdrop_of(db, user)}
