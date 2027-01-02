# SPDX-License-Identifier: AGPL-3.0-or-later
"""A step whose data are there before the run: of the last run (plan 19), or pinned (plan 30). It gives them and does not run.

A walk has them as `reuse`, made by runs/taken.py and runs/beside_pins.py: {step: {"outputs", "input", "status", "error", "times", "made_of",
each as in the step's record, and "when_reached": whether it gives them only once something comes to it}}."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from . import links


def gives(walk: Any, node: dict[str, Any], given: list[Any], outputs_of: tuple[str, ...], started: datetime, clock: float) -> bool:
    """Whether the step of the walk gave the data there are for it, with its record; False: it works as any other."""
    taken = walk.reuse.get(node["id"])
    if taken is None or (taken.get("when_reached") and not given):
        return False
    kept = {name: (taken.get("outputs") or {}).get(name, []) for name in outputs_of}
    outputs = links.again(kept, given, taken.get("made_of"))
    skipped = taken.get("status") == "skipped"
    read_before = walk.by_name.get(node["name"])
    walk.gave(node, outputs, skipped)
    if taken.get("given_before"):  # in an earlier batch: by its name it is read as it was then
        walk.by_name[node["name"]] = read_before
    walk.record(node, "skipped" if skipped else "success", started, clock, list(taken.get("input") or []), outputs, taken.get("error"),
                reused=True, times=taken.get("times", 1), made_of=taken.get("made_of"))
    if walk.collectors:  # in a loop's batches its data are given once (and once in each call of a package)
        walk.reuse[node["id"]] = {**taken, "outputs": {}, "status": "skipped", "given_before": True}
    return True
