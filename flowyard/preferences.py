# SPDX-License-Identifier: AGPL-3.0-or-later
"""An account's own choices of the interface (plan 51), kept in user_preferences: the side panel folded or expanded,
None for as the instance has it (instance_settings.sidebar_default); motion on or off, None for as the system asks;
the background lively or calm, None for as the page has it (the owner, 7. 12.; templates/_look.html)."""
from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from . import audit, instance_settings
from .db import added
from .models import User, UserPreference

CHOICES = {"sidebar": instance_settings.SIDEBARS, "motion": ("on", "off"), "backdrop": ("lively", "calm")}


def own(db: Session, user: User) -> dict[str, str | None]:
    """The account's choices, None for one it has not made."""
    found = db.get(UserPreference, user.id)
    return {column: value if (value := getattr(found, column, None)) in allowed else None
            for column, allowed in CHOICES.items()}


def choose(db: Session, user: User, column: str, value: str | None, *, ip: str | None) -> None:
    """The account's own choice of `column` (None: the default); the same choice again writes nothing."""
    if value is not None and value not in CHOICES[column]:
        raise ValueError(f"unknown {column} {value!r}")
    previous = own(db, user)[column]
    if previous == value:
        return
    if db.get(UserPreference, user.id) is None:
        added(db, UserPreference(user_id=user.id))  # or a second click made the row meanwhile (audit of 24. 12.: a 500)
    db.execute(update(UserPreference).where(UserPreference.user_id == user.id).values({column: value})
               .execution_options(synchronize_session="fetch"))
    audit.record(db, f"user.{column}_changed", actor=user, target_type="user", target_id=user.id,
                 details={"from": previous, "to": value}, ip=ip)


def look_of(db: Session, user: User) -> dict[str, str | None]:
    """What the pages need of the account's choices (the viewer, templates/base.html and _look.html)."""
    chosen = own(db, user)
    return {**chosen, "sidebar": chosen["sidebar"] or instance_settings.sidebar_default(db)}
