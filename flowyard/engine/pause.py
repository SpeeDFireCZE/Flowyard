# SPDX-License-Identifier: AGPL-3.0-or-later
"""A walk that pauses at a step and resumes from its snapshot (plan 35; spec 2026-12-04-flowyard-approval-design.md,
2). The snapshot is what the walk made so far: the full outputs of every finished step (not the records' cut
copies; expressions read them by the steps' names), the walk's position and last items, and what the waiting step
kept. A resumed walk gives the finished steps' outputs again without running them and without new records, and
runs the waiting step again with StepContext.wake. Kept in the database by flowyard/runs/approvals.py."""
from __future__ import annotations

import json
from typing import Any

from ..i18n_keys import N_
from . import items as item_tools
from . import links, loops, packages

MAX_BYTES = 64 * 2**20  # the walk's own cap of a step's output
TOO_MUCH_TO_WAIT = N_("Too much data to wait with: at most about 64 MB.")
IN_A_LOOP = N_("A step cannot wait inside a loop's batch.")
WAITS = ("approval", "formWait")  # the steps that wait for a person (plans 35, 49)


def snapshot(walk: Any, node_id: str, kept: dict[str, Any]) -> dict[str, Any]:
    """What a walk paused at `node_id` must keep to go on later; the packages' records are written first, so the
    position kept comes after them (review of plan 38, I3)."""
    packages.flush(walk)
    kept = {key: sorted(value) if isinstance(value, (set, frozenset)) else value for key, value in kept.items()}
    inside = _in_loops(walk)
    made_of = {one: links.numbers(outputs, _given(walk, one)) for one, outputs in walk.produced.items() if one not in inside}
    return {"node_id": node_id, "produced": walk.produced, "skipped": sorted(walk.skipped), "position": walk.position,
            "last": walk.last, "kept": kept, "made_of": made_of}


def _given(walk: Any, node_id: str) -> list[Any]:
    """The items that came to a step of the walk."""
    return [one for name, items in walk.given(walk.nodes[node_id]).items() if name != loops.BACK for one in items]


def _in_loops(walk: Any) -> set[str]:
    """The steps of the loops' batches: what they gave is the last batch's."""
    return set().union(*(loops.body(one, walk.forward) for one in loops.loop_ids(walk.definition)))


def problem(walk: Any, made: dict[str, Any]) -> str | None:
    """Why a walk cannot wait with the snapshot `made`; None when it can."""
    if walk.collectors:
        return IN_A_LOOP
    size = len(json.dumps(made, separators=(",", ":"), default=str).encode())
    return TOO_MUCH_TO_WAIT if size > MAX_BYTES else None


def restore(walk: Any, waking: dict[str, Any] | None, order: list[str]) -> set[str]:
    """Put a resumed walk's snapshot back into it, its steps in `order`; the ids of the steps that finished before the pause
    (none for a walk that is not resumed)."""
    if waking is None:
        return set()
    paused, inside = waking["paused"], _in_loops(walk)
    produced, made_of = dict(paused["produced"]), paused.get("made_of") or {}
    walk.produced = produced
    for node_id in [one for one in order if one in produced]:  # each behind those it got its items from
        given = [] if node_id in inside else _given(walk, node_id)
        produced[node_id] = links.again(produced[node_id], given, made_of.get(node_id))
    walk.stale = {walk.nodes[one]["name"] for one in inside}
    walk.skipped = set(paused.get("skipped", ()))
    # the data by the steps' names, from their outputs; a run that waits since before 1.2.3 kept them beside those
    walk.by_name.update(paused.get("by_name") or {
        node["name"]: item_tools.data_of(item_tools.by_name(node.get("type"), produced[node_id], node_id in walk.skipped))
        for node_id, node in walk.nodes.items() if node_id in produced})
    walk.position = paused["position"]
    walk.last = list(paused["last"])
    return set(produced)


def wake(waking: dict[str, Any] | None, node_id: str, context: Any) -> None:
    """The waiting step of a resumed walk learns why it runs again, with what it kept."""
    if waking is not None and waking["paused"]["node_id"] == node_id:
        context.wake, context.kept = waking["wake"], dict(waking["paused"]["kept"])


def passed(walk: Any, node: dict[str, Any], walked: set[str]) -> bool:
    """Whether a resumed walk passes this step: it finished before the pause (its outputs are back, its record is
    there); a Loop's body is passed with it (review of plans 34-36, C1: a Loop walked again gave Done nothing)."""
    if node["id"] not in walk.done:
        return False
    if node.get("type") == loops.LOOP:
        walked |= loops.body(node["id"], walk.forward) & walk.members
    return True
