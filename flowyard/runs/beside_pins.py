# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the steps of a run do beside pinned data (plans 30 and 99), the editor's only.

A run by hand, or of a call to one step, is for working on what comes after the pinned steps. They give their data at once,
whatever comes before them, and a step that leads only to them does not run, unless one that runs reads it.

The run of a test call through the whole flow goes as in production: every step runs, decides, asks and answers, and a pinned one
gives its data in place of its work once something comes to it. When the call goes another way it gives nothing (second review of
plan 99: a payment was made that somebody had just rejected)."""
from __future__ import annotations

import functools
import json
from collections.abc import Iterable
from typing import Any

from .. import nodes, step_names
from ..engine import StepFailed, is_off, loops, packages, walk
from ..engine import items as item_tools
from ..i18n_keys import N_
from ..projects import FieldProblem, Invalid
from .start import CALLED

PINS_EDITOR_ONLY = N_("Pinned data go with the editor's content only.")
BAD_PINS = N_("The pinned data do not fit the steps: {detail}")
MAX_PINNED = 8 * 2**20  # characters of the pins of one run, as JSON
ANSWERING = ("respondToWebhook", "formEnding")  # the steps that give a call its answer


def checked_pins(definition: dict[str, Any], pinned: Any) -> dict[str, dict[str, Any]]:
    """The reuse of the pinned steps ({step: {output: items}}): steps of the content, items as items; Invalid when not.
    Only the outputs a step has now are taken, its error too while it sends failed items there: a pin of a case
    removed or of Other turned off would block every run of the editor until Unpin (review of plans 74-75, I2)."""
    def refused(detail: str) -> Invalid:
        return Invalid([FieldProblem("pinned", BAD_PINS, {"detail": detail})])

    if not pinned:
        return {}
    if not isinstance(pinned, dict) or len(json.dumps(pinned, default=str)) > MAX_PINNED:
        raise refused("not an object of at most 8 MB")
    by_id = {node.get("id"): node for node in definition.get("nodes", [])}
    found: dict[str, dict[str, Any]] = {}
    for node_id, outputs in pinned.items():
        step = nodes.REGISTRY.get((by_id.get(node_id) or {}).get("type"))
        if step is None:
            raise refused(f"no step {str(node_id)[:64]}")
        if not isinstance(outputs, dict) or not all(isinstance(items, list) for items in outputs.values()):
            raise refused(f"the outputs of {by_id[node_id].get('name')}")
        has = step.outputs_with(by_id[node_id])
        try:
            checked = {name: [item_tools.checked(item) for item in items] for name, items in outputs.items()
                       if name in has}
        except StepFailed:
            raise refused(f"the items of {by_id[node_id].get('name')}") from None
        found[node_id] = {"outputs": checked, "input": [], "times": 0}  # not of the last run (runs/taken.py)
    return found


def leading_only_to(edges: list[dict[str, Any]], pinned: set[str], must_run: set[str]) -> set[str]:
    """The steps, not pinned, whose every connection of `edges` goes to a pinned step or to another of these (plan 30): they need
    not run; a step with no way out, one way to a step that runs, or one of `must_run` runs. From the pinned ones back, each
    connection looked at once."""
    leading: dict[str, set[str]] = {}
    following: dict[str, set[str]] = {}  # the steps after each that run, as far as is known
    for edge in edges:
        following.setdefault(edge["from"], set()).add(edge["to"])
        leading.setdefault(edge["to"], set()).add(edge["from"])
    skipped: set[str] = set()
    do_not_run = list(pinned)
    while do_not_run:
        now = do_not_run.pop()
        for before in leading.get(now, ()):
            following[before].discard(now)
            if not following[before] and before not in pinned and before not in must_run:
                skipped.add(before)
                do_not_run.append(before)
    return skipped


def _read_by(definition: dict[str, Any], edges: list[dict[str, Any]]) -> dict[str, set[str]]:
    """{step: the steps whose data it reads}; one turned off reads nothing. `edges`: the connections between the run's steps."""
    ids = {node["name"]: node["id"] for node in definition["nodes"]}
    from_there_on = functools.cache(lambda node_id: loops.reached([node_id], edges))  # worked out once, however many read the origin

    def read(node: dict[str, Any]) -> set[str]:
        reads = step_names.read_in(node)
        if reads.anything:  # by names that only the run knows: it may be any of them
            return set(ids.values())
        by_name = {ids[name] for name in reads.names if name in ids}
        # origin goes from item to item through all the steps between
        return by_name.union(*(from_there_on(ids[name]) for name in reads.origins if name in ids))

    return {node["id"]: set() if is_off(node) else read(node) for node in definition["nodes"]}


def _called_by(definition: dict[str, Any], cut: packages.Cut | None, pinned: set[str]) -> dict[str, set[str]]:
    """{step Run package: the steps that its call gives items to}; one turned off calls nothing. `cut`: of a run to a package's step."""
    inside = {package_id: packages.given_items(definition, package_id, cut, pinned) for package_id in packages.package_ids(definition)}
    return {node["id"]: inside.get(str((node.get("params") or {}).get("package")), set())
            for node in definition["nodes"] if node["type"] == packages.RUN and not is_off(node)}


def _read_among(skipped: set[str], readers: set[str], read_by: dict[str, set[str]]) -> set[str]:
    """Those of `skipped` that the steps `readers` read, and those that these read in turn: they will be at work too."""
    found: set[str] = set()
    while readers:
        read = set().union(*(read_by[one] for one in readers))
        readers = (read & skipped) - found
        found |= readers
    return found


def _not_needed(definition: dict[str, Any], edges: list[dict[str, Any]], pinned: set[str], with_data: set[str], must_run: set[str],
                walked: set[str], cut: packages.Cut | None) -> set[str]:
    """The steps that a run leaves out: leading_only_to(), but for those that a step at work reads (steps["Order"]): left out they gave it
    nothing, and nobody was told (review of plan 99). `edges`, `cut`: as in _read_by() and _called_by(); `with_data`: the steps whose data are
    there, pinned or of the last run; `must_run`: those never left out; `walked`: those the run goes through."""
    read_by, called_by = _read_by(definition, edges), _called_by(definition, cut, pinned)
    while True:
        skipped = leading_only_to(edges, pinned, must_run) - with_data
        idle = with_data | skipped
        at_work = walked - idle
        for call in at_work & called_by.keys():
            at_work |= called_by[call] - idle
        needed = _read_among(skipped, at_work, read_by)
        if not needed:
            return skipped
        must_run = must_run | needed  # and with them what leads to them


def with_pins(reused: dict[str, Any], definition: dict[str, Any], pinned: dict[str, dict[str, Any]], start_id: str, stop_at: str | None,
              stop_before: bool, *, called: bool = False) -> dict[str, dict[str, Any]]:
    """What a run takes from the last one (`reused`) and from the editor's pins (checked_pins), and the steps it leaves out: {step: its data
    and how it gives them} (engine/reuse.py). `called`: a call of the test address began it, and gave the start its data, which count
    whatever is pinned to it."""
    if not pinned:
        return reused
    if called and stop_at is None:  # as in production: every step runs, and a pinned one gives its data once something comes to it
        return {node_id: {**pin, "when_reached": True} for node_id, pin in pinned.items() if node_id != start_id}
    target, before, cut = packages.through(definition, start_id, stop_at, stop_before)
    by_id = {node["id"]: node for node in definition["nodes"]}
    forward, live = loops.forward(definition), loops.live(definition)
    bodies = {loop_id: loops.body(loop_id, forward) for loop_id in loops.loop_ids(definition)}

    def loops_around(steps: Iterable[str]) -> set[str]:
        return {loop_id for loop_id, body in bodies.items() if not body.isdisjoint(steps)}

    # what the way to the step leads through: its loops, and the calls of its package (code review of 1.2.1: a pinned call never called it)
    run_though_pinned = loops_around({stop_at} if cut is None else cut.calls)
    if cut is not None:
        run_though_pinned |= cut.calls
    if called:
        run_though_pinned.add(start_id)
    if stop_before:  # the step is there to show what comes into it
        run_though_pinned.add(stop_at)
    pins = {node_id: pin for node_id, pin in pinned.items() if node_id not in run_though_pinned}
    must_run = run_though_pinned | loops_around(pins)  # also when they lead only to pinned steps
    if stop_at is not None:
        must_run.add(stop_at)
    elif by_id[start_id]["type"] in CALLED:  # Run waits for a call unless data are pinned to the start itself
        must_run.add(start_id)
    if called:
        must_run |= {node_id for node_id, node in by_id.items() if node["type"] in ANSWERING and not is_off(node)}
    # what comes after the start, or after a pinned step, which gives its data wherever it stands
    walked = (walk.members_of(definition, start_id, target, before) or set()) & loops.reached([start_id, *pins], live)
    on_the_way = walked | {node_id for node_id, node in by_id.items() if node.get("package")}
    edges = [edge for edge in live if edge["to"] in on_the_way]  # not those to steps beside the way
    with_data = {**reused, **pins}
    skipped = _not_needed(definition, edges, set(pins), set(with_data), must_run, walked, cut)
    return {**with_data, **{node_id: {"outputs": {}, "input": [], "status": "skipped", "times": 0} for node_id in skipped}}
