# SPDX-License-Identifier: AGPL-3.0-or-later
"""The looks outside for what the workflows that are on wait for: the mailboxes (mailboxes.py) and the chats
(chats.py)."""
from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ..models import utcnow

log = logging.getLogger("flowyard.runs")

AT_ONCE = 4  # places looked at together: a slow server never holds the others


class Poller:
    """A thread of the server that claims the places due every `every` seconds and looks at each on a thread of its own,
    AT_ONCE of them at a time, those that only wait for an answer (`waits`) beside them. A place still being looked at is
    not claimed again. Each look wakes the workers for its runs; stop() gives back the places being looked at, so the
    next server looks at once, and never waits for one (the threads end with the process).

    `claim(db, now, busy)` gives the places taken, each a dict with its `id`; `look(place, stopping)` the runs it queued;
    `give_back(db, place, now)` makes a claimed place due."""

    def __init__(self, name: str, database: Any, *, claim: Callable[..., list[dict[str, Any]]],
                 look: Callable[..., list[int]], give_back: Callable[..., None], every: float, wake: Any = None) -> None:
        self.name, self.database, self.every, self.wake = name, database, every, wake
        self.claim, self.look, self.give_back = claim, look, give_back
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._loop, name=f"flowyard-{name}", daemon=True)
        self.slots = threading.BoundedSemaphore(AT_ONCE)
        self.busy: dict[int, dict[str, Any]] = {}
        self.lock = threading.Lock()

    def round(self, now: datetime) -> list[threading.Thread]:
        """One pass: the places due, each being looked at on its thread."""
        with self.lock:
            busy = frozenset(self.busy)
        with self.database.session() as db:
            claimed = self.claim(db, now, busy)
        looks = [threading.Thread(target=self._one, args=(place,), name=f"flowyard-{self.name}-look", daemon=True)
                 for place in claimed]
        with self.lock:
            self.busy.update((place["id"], place) for place in claimed)
        for one in looks:
            one.start()
        return looks

    def _one(self, place: dict[str, Any]) -> None:
        with contextlib.nullcontext() if place.get("waits") else self.slots:
            if self.stopped.is_set():
                return  # stop() gives it back
            try:
                if self.look(place, self.stopped.is_set) and self.wake is not None:
                    self.wake()
            except Exception as error:  # noqa: BLE001 - said by its kind only: its words can carry a message's content
                log.warning("a look of the %s failed: %s", self.name, type(error).__name__)
        with self.lock:
            if not self.stopped.is_set():
                self.busy.pop(place["id"], None)

    def _loop(self) -> None:
        while not self.stopped.wait(self.every):
            try:
                self.round(utcnow())
            except Exception as error:  # noqa: BLE001 - the next pass tries again
                if not self.database.away.tells(error):
                    log.warning("the %s could not be looked at: %s", self.name, type(error).__name__)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(10)
        with self.lock:
            left = list(self.busy.values())
        if left:
            with self.database.session() as db:
                for place in left:
                    self.give_back(db, place, utcnow())
