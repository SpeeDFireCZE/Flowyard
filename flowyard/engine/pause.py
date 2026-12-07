# SPDX-License-Identifier: AGPL-3.0-or-later
"""A walk that pauses at a step and resumes from its snapshot (plan 35; spec 2026-12-04-flowyard-approval-design.md,
2). The snapshot is what the walk made so far: the full outputs of every finished step (not the records' cut
copies), the data expressions read by step name, the walk's position and last items, and the waiting step's kept
and said. A resumed walk gives the finished steps' outputs again without running them and without new records, and
runs the waiting step again with StepContext.wake. Kept in the database by flowyard/runs/approvals.py."""
from __future__ import annotations

import json
from typing import Any

from ..i18n_keys import N_
from . import loops, packages

MAX_BYTES = 64 * 2**20  # the walk's own cap of a step's output
TOO_MUCH_TO_WAIT = N_("Too much data to wait with: at most about 64 MB.")
IN_A_LOOP = N_("A step cannot wait inside a loop's batch.")
WAITS = ("approval", "formWait")  # the steps that wait for a person (plans 35, 49)


def snapshot(walk: Any, node_id: str, produced: dict[str, Any], kept: dict[str, Any],
             said: dict[str, Any]) -> dict[str, Any]:
    """What a walk paused at `node_id` must keep to go on later; the packages' records are written first, so the
    position kept comes after them (review of plan 38, I3)."""
    packages.flush(walk)
    kept = {key: sorted(value) if isinstance(value, (set, frozenset)) else value for key, value in kept.items()}
    return {"node_id": node_id, "produced": produced, "by_name": walk.by_name, "position": walk.position,
            "last": walk.last, "kept": kept, "said": said}


def size_ok(made: dict[str, Any]) -> bool:
    """Whether a snapshot fits the run's caps, as JSON."""
    return len(json.dumps(made, separators=(",", ":"), default=str).encode()) <= MAX_BYTES


def problem(walk: Any, made: dict[str, Any]) -> str | None:
    """Why a walk cannot wait with the snapshot `made`; None when it can."""
    if walk.collectors:
        return IN_A_LOOP
    if not size_ok(made):
        return TOO_MUCH_TO_WAIT
    return None


def restore(walk: Any, waking: dict[str, Any] | None, produced: dict[str, Any]) -> set[str]:
    """Put a resumed walk's snapshot back into it and `produced`; the ids of the steps that finished before the
    pause (none for a walk that is not resumed)."""
    if waking is None:
        return set()
    paused = waking["paused"]
    produced.update(paused["produced"])
    walk.by_name.update(paused["by_name"])
    walk.position = paused["position"]
    walk.last = list(paused["last"])
    return set(paused["produced"])


def wake(waking: dict[str, Any] | None, node_id: str, context: Any) -> None:
    """The waiting step of a resumed walk learns why it runs again, with what it kept."""
    if waking is not None and waking["paused"]["node_id"] == node_id:
        context.wake, context.kept = waking["wake"], dict(waking["paused"]["kept"])


def passed(walk: Any, node: dict[str, Any], members: set[str], walked: set[str]) -> bool:
    """Whether a resumed walk passes this step: it finished before the pause (its outputs are back, its record is
    there); a Loop's body is passed with it (review of plans 34-36, C1: a Loop walked again gave Done nothing)."""
    if node["id"] not in walk.done:
        return False
    if node.get("type") == loops.LOOP:
        walked |= loops.body(walk.definition, node["id"], walk.forward) & members
    return True
