# SPDX-License-Identifier: AGPL-3.0-or-later
"""PostgreSQL's pool as an admin sets it in Settings → Database (plan 56; the owner, 6. 12.: in the GUI, not by variables;
the choices as the owner's Jellyscope, jellyscope/db.py "Connection pool"): on or off (off: a connection for
each use, PgBouncer or pgpool in front) and the most connections at once, by default the workers + 8. Kept in the
instance's settings; applied at once (Database.reconfigure) and at every start, once the database is open."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from . import audit, instance_settings
from .i18n_keys import N_
from .projects import FieldProblem, Invalid

SIZE_KEY = "database.pool_size"
ON_KEY = "database.pool"
BEYOND_WORKERS = 8  # besides the workers, the pages and the loops in the background take connections
HIGHEST = 100
ABOVE_WORKERS = 2  # the least beyond the workers (review of plans 55-59, I5): under it the pages would wait
NOT_A_SIZE = N_("Enter a whole number from {low} to {high}.")


def default_size(workers: int) -> int:
    return workers + BEYOND_WORKERS


def lowest(workers: int) -> int:
    """The least the pool may hold: the workers, the loops and the pages share it; fewer and most requests would
    wait and say "busy", Settings with them (manage.py reset-pool is the way back)."""
    return workers + ABOVE_WORKERS


def chosen(db: Session, workers: int) -> tuple[int, bool]:
    """(the most connections, whether the pool is on) as saved; the defaults otherwise."""
    size = instance_settings.get(db, SIZE_KEY)
    fits = size and size.isdigit() and lowest(workers) <= int(size) <= HIGHEST
    return (int(size) if fits else default_size(workers), instance_settings.get(db, ON_KEY) != "0")


def save(db: Session, typed: str | None, on: bool, *, workers: int, actor: Any, ip: str | None) -> tuple[int, bool]:
    """The pool from the page: an empty size is the default; Invalid names a wrong one. Changes are audited."""
    text = (typed or "").strip()
    if not text:
        size = default_size(workers)
    elif not text.isdigit() or not lowest(workers) <= int(text) <= HIGHEST:
        raise Invalid([FieldProblem("pool_size", NOT_A_SIZE, {"low": lowest(workers), "high": HIGHEST})])
    else:
        size = int(text)
    before = chosen(db, workers)
    for key, old, new, stored in ((SIZE_KEY, before[0], size, str(size)), (ON_KEY, before[1], on, "1" if on else "0")):
        if old != new:
            instance_settings.set(db, key, stored)
            audit.record(db, "settings.changed", actor=actor, target_type="settings", target_id=key,
                         details={"changes": {key: {"from": old, "to": new}}}, ip=ip)
    return size, on


def reset(db: Session, actor: Any = None) -> bool:
    """The defaults again (manage.py reset-pool; tests): whether anything changed. Audited when it did."""
    changed = any(instance_settings.get(db, key) for key in (SIZE_KEY, ON_KEY))
    for key in (SIZE_KEY, ON_KEY):
        instance_settings.set(db, key, "")
    if changed and actor is not None:  # manage.py's actor is no account: its audit_email names it
        audit.record(db, "settings.changed", actor_email=getattr(actor, "audit_email", None), target_type="settings",
                     target_id=SIZE_KEY, details={"changes": {"database.pool": {"to": "defaults"}}})
    return changed


def apply_saved(database: Any, workers: int) -> None:
    """The saved pool for `database` (at the start, once it is open; after a save)."""
    if database.backend != "postgresql":
        return
    with database.session() as db:
        size, on = chosen(db, workers)
    database.reconfigure(pool_size=size, pooled=on)
