# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runs that do not end when they should (plan 97). A run ends where its step looks whether it may go on; one that never looks, a library that
waits for ever, held its worker for good, past Cancel and past the run's time limit. Such a run is ended without its thread, which Python cannot
end: that one is left behind until its step returns, writes nothing and takes no run any more, and another one has its place."""
from __future__ import annotations

import dataclasses
import logging
import math
import threading
import time
from typing import Any, NamedTuple

from ..engine import walk
from ..i18n_keys import N_
from . import queue

log = logging.getLogger("flowyard.runs")

GIVE_UP = 15.0  # seconds a run has to end once it is asked to
LATE = 30.0  # and past its time limit
MOST_BEHIND = 20  # threads left behind at once: one more stuck one keeps its place, for each holds the data of its run, and may count on
MOST_A_LOOK = 5.0  # as many of them pass at most between two looks: while the database is away nobody looks, and no run can end
NOT_HEARD = N_("A step did not stop when it was asked to, so the run was ended without it.")


@dataclasses.dataclass
class Running:
    """A run that a worker of this server holds."""
    worker_id: str
    stop: threading.Event = dataclasses.field(default_factory=threading.Event)
    thread: threading.Thread = dataclasses.field(default_factory=threading.current_thread)  # the worker's
    ends: float = math.inf  # time.monotonic() at which its time limit is up
    context: walk.RunContext | None = None  # with the step it is at
    has_ended: bool = False  # its end is written: its thread may tidy up for long, but no longer than the run might have gone on
    had: float | None = None  # seconds it had to end since a look saw that it should

    @property
    def at(self) -> tuple[str, str, float] | None:
        """The step it is at, its name and since when (walk.RunContext.at); None before its first one."""
        return self.context.at if self.context is not None else None

    def is_overdue(self, now: float, passed: float) -> bool:
        """Whether it had its time to end; `passed`: the seconds since the last look."""
        is_asked = self.stop.is_set() and not self.has_ended
        if not is_asked and now <= self.ends:
            return False
        self.had = 0.0 if self.had is None else self.had + passed
        return self.had > (GIVE_UP if is_asked else LATE)


class Step(NamedTuple):
    """A step that did not stop, and the run it was in."""
    workflow_id: int
    execution_id: int
    name: str


class Behind:
    """The threads left behind, each until its step returns, with that step."""

    def __init__(self) -> None:
        self.threads: dict[threading.Thread, Step | None] = {}
        self.looked = time.monotonic()  # when look() was here last

    def add(self, thread: threading.Thread, step: Step | None) -> None:
        alive = {one: its_step for one, its_step in self.threads.items() if one.is_alive()}
        self.threads = {**alive, thread: step}  # a new dict: others read the old one meanwhile

    def count(self) -> int:
        return sum(1 for one in self.threads if one.is_alive())

    def steps(self) -> list[Step]:
        """For the notice to the admins (watch.py)."""
        return [step for one, step in self.threads.items() if step is not None and one.is_alive()]


def at(workers: Any, execution_id: int) -> tuple[str, float] | None:
    """(the name of the step that a run is at, for how many seconds), of a run this server runs now."""
    held = workers.running.get(execution_id)
    at_step = held.at if held is not None else None
    if at_step is None:
        return None
    _node_id, name, since = at_step
    return name, time.monotonic() - since


def look(workers: Any) -> None:
    """At each beat: a thread at a run that had its time to end is left behind, and another one has its place. Its runs are ended in a thread of
    their own, for the database may take its time, and the leases of the others do not wait."""
    now = time.monotonic()
    with workers.lock:  # its step may return at any moment: before this it goes on as ever, behind it all its runs are taken from it
        passed = min(now - workers.behind.looked, MOST_A_LOOK)
        workers.behind.looked = now
        late = {one.thread for one in list(workers.running.values()) if one.is_overdue(now, passed)}
        left = [_leave_behind(workers, thread) for thread in late]
    if left:
        workers.fill()
    for runs in left:
        threading.Thread(target=_end_without_thread, args=(workers, runs), name="flowyard-runs-let-go", daemon=True).start()


def _leave_behind(workers: Any, thread: threading.Thread) -> dict[int, Running]:
    """The thread has its place no more, nor its runs, which are given: one, and then those it called and waits for. All of them stop: the one
    that called a stuck one went on with its next step once that came back."""
    runs = {execution_id: one for execution_id, one in workers.running.items() if one.thread is thread}
    for execution_id, one in runs.items():
        one.stop.set()
        del workers.running[execution_id]
    if workers.behind.count() < MOST_BEHIND:
        for number, held in list(workers.by_number.items()):
            if held is thread:
                del workers.by_number[number]
        workers.behind.add(thread, _stuck_at(runs))
    return runs


def _stuck_at(runs: dict[int, Running]) -> Step | None:
    """The step that a thread is at: that of the run called last, where the one before it only waits."""
    for execution_id, one in reversed(runs.items()):
        if one.at is not None:
            _node_id, name, _since = one.at
            return Step(one.context.workflow_id, execution_id, name)
    return None


def _end_without_thread(workers: Any, runs: dict[int, Running]) -> None:
    log.warning("runs %s did not stop: ended without their thread, which stays until its step returns", sorted(runs))
    try:
        _end(workers, runs)
    except Exception:  # noqa: BLE001 - the database is away; nobody renews their leases any more
        log.warning("runs %s could not be ended: their leases end them", sorted(runs), exc_info=True)


def _end(workers: Any, runs: dict[int, Running]) -> None:
    """Write the end of each, the called ones first, as they would end; what one that was stopped had called is stopped with it."""
    with workers.database.session() as db:
        asked = queue.cancel_requested(db, list(runs))
    is_stopped, ends = False, []
    for execution_id, one in runs.items():
        is_stopped = is_stopped or execution_id in asked
        how = {"status": "canceled"} if is_stopped else _failure(one)
        ends.append((execution_id, one.worker_id, how))
    for execution_id, worker_id, how in reversed(ends):
        workers.end(execution_id, worker_id, **how)


def _failure(one: Running) -> dict[str, Any]:
    """The end of a run that nobody asked to stop: it took too long, or its thread was lost with another run."""
    how = {"status": "error", "error_message": NOT_HEARD, "error_values": None, "error_node_id": one.at[0] if one.at else None}
    if one.context is not None and time.monotonic() > one.ends:
        how |= {"error_message": walk.TOO_LONG, "error_values": {"minutes": one.context.max_minutes}}
    return how
