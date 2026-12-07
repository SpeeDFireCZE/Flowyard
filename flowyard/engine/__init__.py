# SPDX-License-Identifier: AGPL-3.0-or-later
"""The engine of runs (design of runs, B2): walk.run() walks a definition from the step a run
starts with, items.py holds what an item is, expressions.py the {{ }} sandbox. The engine knows
nothing of the web or the database: the queue (flowyard/runs) gives it a RunContext and writes
each step's record as it comes."""
from __future__ import annotations

from typing import Any


class StepFailed(Exception):
    """A step's work failed for one item (or for the whole batch of a batch step). `message` is a
    translation key; `values` fill its placeholders when it is read."""

    def __init__(self, message: str, **values: Any) -> None:
        super().__init__(message)
        self.message = message
        self.values = values


class WaitForAnswer(Exception):
    """Raised by a step to pause the run at it (plan 35: Approval): the walk keeps what the run made so far and
    stops with the outcome "waiting"; a later resume runs the step again with StepContext.wake set. `said`: what
    the step wants kept with the snapshot (the channels it reached, ...)."""

    def __init__(self, said: dict[str, Any] | None = None) -> None:
        super().__init__("waiting")
        self.said = said or {}
        self.kept: dict[str, Any] = {}  # the step's StepContext.kept, filled in by the walk
