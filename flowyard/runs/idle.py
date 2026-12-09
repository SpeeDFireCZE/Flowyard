# SPDX-License-Identifier: AGPL-3.0-or-later
"""The idle worker threads of a server (plan 75; the owner, 9. 12. 2026: up to 256 runs at once; runs/workers.py).

Only SCOUTS idle threads, whichever they are, look for queued runs each poll (a run queued by another server is taken
within a poll while any thread is idle); the others wait in reserve to be woken, IDLE_WAIT at most, so many threads
cost no more queries. A wake (a run queued here, or a thread that took one while more wait) goes to one waiting thread,
or is kept for the next that would wait; a thread that takes a run sends one from the reserve to scout instead (review
of plans 74-75, M5)."""
from __future__ import annotations

import threading
from collections.abc import Callable

SCOUTS = 4
IDLE_WAIT = 30.0


class Idle:
    def __init__(self) -> None:
        self.lock = threading.Condition()  # the scouts wait on it, the reserve on `reserve` (the same lock)
        self.reserve = threading.Condition(self.lock)  # type: ignore[arg-type] - one lock for both
        self.woken = self.scouting = self.reserved = 0

    def wake(self, most: int) -> None:
        with self.lock:
            self.woken = min(self.woken + 1, max(most, 1))
            self._notify_one()

    def _notify_one(self) -> None:  # with the lock held: a scout, else one in reserve
        (self.lock if self.scouting else self.reserve).notify()

    def promote(self) -> None:
        """A thread that took a run looks no more: one in reserve scouts instead."""
        with self.lock:
            if self.reserved and self.scouting < SCOUTS:
                self.reserve.notify()

    def wake_all(self) -> None:
        with self.lock:
            self.lock.notify_all()
            self.reserve.notify_all()

    def wait(self, poll: float, stays: Callable[[], bool]) -> None:
        """Wait a poll as a scout, or in reserve; `stays`, read under the lock (a resize's or a stop's wake_all comes
        after, never a wait it missed): false for a thread past the count or stopped, which takes no wake and passes
        one on."""
        with self.lock:
            if not self.woken and stays():
                if self.scouting < SCOUTS:
                    self.scouting += 1
                    try:
                        self.lock.wait(poll)
                    finally:
                        self.scouting -= 1
                else:
                    self.reserved += 1
                    try:
                        self.reserve.wait(IDLE_WAIT)
                    finally:
                        self.reserved -= 1
            if self.woken and stays():
                self.woken -= 1
            elif self.woken:
                self._notify_one()
