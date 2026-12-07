# SPDX-License-Identifier: AGPL-3.0-or-later
"""Maintenance of the instance (plan 48; the owner, 5. 12.: maintenance, with a bar so that people know): while the
database moves, every page shows a bar that says so, every write answers 503 with Retry-After (GuardMiddleware) and
the background loops take no work (the schedules, the queue, the mailboxes, the chats, the tasks). One process takes
it; the state lives in it."""
from __future__ import annotations

import threading
from typing import Any

from .i18n_keys import N_

MOVING = N_("Flowyard is moving to another database. Changes are paused; it will be back in a moment.")
# The phases of a move, as its waiting page says them (plan 55: the move live)
PHASES = {"waiting": N_("Waiting for the runs that run…"), "copying": N_("Copying the data"),
          "restarting": N_("Starting on the new database…")}
RETRY_AFTER = "30"

_lock = threading.Lock()
_IDLE = {"step": "", "phase": None, "table": None, "done": 0, "total": 0}
_state: dict[str, Any] = {"on": False, "reason": None, "since": None, **_IDLE}


def begin(reason: str) -> None:
    from .models import utcnow

    with _lock:
        _state.update(on=True, reason=reason, since=utcnow(), **_IDLE)


def try_begin(reason: str) -> bool:
    """Begin unless a maintenance is on already (a second Move, a second admin): whether it began (review of plans 48
    and 49, I1)."""
    from .models import utcnow

    with _lock:
        if _state["on"]:
            return False
        _state.update(on=True, reason=reason, since=utcnow(), **_IDLE)
        return True


def end() -> None:
    with _lock:
        _state.update(on=False, reason=None, since=None, **_IDLE)


def on() -> bool:
    return bool(_state["on"])


def step(text: str) -> None:
    """What the maintenance does now (the move's table), for the page."""
    with _lock:
        _state["step"] = text


def progress(phase: str, *, table: str | None = None, done: int = 0, total: int = 0) -> None:
    """The move's phase (PHASES) and, while it copies, its table and rows written of all; the pages' bar shows the
    table and the share."""
    with _lock:
        _state.update(phase=phase, table=table, done=done, total=total)
        if phase == "copying" and table:
            _state["step"] = f"{table} ({done * 100 // total if total else 100} %)"


def state() -> dict[str, Any]:
    with _lock:
        return dict(_state)
