# SPDX-License-Identifier: AGPL-3.0-or-later
"""Packages of steps (plan 38; spec 2026-12-04-flowyard-step-packages-design.md): a package is drawn once as a frame
on the canvas and called from the flow by Run package. In the definition: `packages` ([{"id", "name", "folded"}])
and a step's `package` (the id of the one it is in). A package has one Package input and one Package output, its steps
connect only among themselves, and it holds nothing of NOT_IN_A_PACKAGE (so no package calls another).
The check of a definition and the engine read packages through this module."""
from __future__ import annotations

import dataclasses
from collections.abc import Iterable
from typing import Any, NamedTuple

from ..i18n_keys import N_
from . import StepFailed, is_off, listed, loops

INPUT, OUTPUT, RUN = "packageInput", "packageOutput", "runPackage"
MAX_ID, MAX_NAME = 64, 60
NOT_IN_A_PACKAGE = ("loop", "approval", "formWait", RUN)  # and every start (a trigger); no package inside one (v1)
BAD_PACKAGES = N_("A workflow's packages each have an id and a name of 1 to 60 characters.")
NAME_TAKEN = N_("Two packages have the same name.")
UNKNOWN_PACKAGE = N_("This step names a package the workflow does not have.")
ONE_INPUT_ONE_OUTPUT = N_("A package has one Package input and one Package output.")
ACROSS_A_FRAME = N_("A connection leads into or out of a package: Run package calls it.")
NOT_INSIDE = N_("A package holds no start, Loop, Approval, Form or Run package.")
NO_SUCH_PACKAGE = N_("Choose a package of this workflow.")
ENDS_IN_A_PACKAGE = N_("Package input and Package output live only in a package.")
NOT_REACHED_IN_PACKAGE = N_("Package input does not reach this step: connect it inside its package.")
ENDS_ON = N_("A package's input and output are never turned off.")


def package_ids(definition: dict[str, Any]) -> set[str]:
    return {one["id"] for one in listed(definition, "packages") if isinstance(one.get("id"), str)}


def members(definition: dict[str, Any], package_id: str) -> set[str]:
    return {node["id"] for node in definition.get("nodes", []) if node.get("package") == package_id}


def ends(definition: dict[str, Any], package_id: str) -> tuple[str | None, str | None]:
    """(its Package input's id, its Package output's id); None for one it does not have exactly once."""
    inside = [node for node in definition.get("nodes", []) if node.get("package") == package_id]
    found = [[node["id"] for node in inside if node.get("type") == kind] for kind in (INPUT, OUTPUT)]
    return tuple(one[0] if len(one) == 1 else None for one in found)  # type: ignore[return-value]


class Cut(NamedTuple):
    """A run to a step of a package: each of these calls runs only the way to the step, `without` it if so asked."""

    step: str
    calls: frozenset[str]
    without: bool


def through(definition: dict[str, Any], start: str, stop_at: str | None,
            stop_before: bool = False) -> tuple[str | frozenset[str] | None, bool, Cut | None]:
    """A run to a step of a package (the owner, 11. 12.: a run to the package's input said no start leads there) goes
    to every Run package that calls it (turned on, reached by connections turned on), and each of those calls only to
    the step: whichever call the items take reaches it, and none goes past it (code review of 1.2.1: one call chosen
    by its distance got nothing behind an IF). (the calls the run goes to, False, Cut); for a step of no package, or of
    one no call leads to, as given and None."""
    package_id = next((node.get("package") for node in definition.get("nodes", []) if node.get("id") == stop_at), None)
    entry = ends(definition, package_id)[0] if package_id else None
    edges = loops.live(definition)
    if entry is None or stop_at not in loops.reached([entry], edges):
        return stop_at, stop_before, None
    reached = loops.reached([start], edges)
    calls = frozenset(node["id"] for node in definition["nodes"] if node.get("type") == RUN and node["id"] in reached
                      and (node.get("params") or {}).get("package") == package_id
                      and not is_off(node))  # one turned off calls nothing
    return (calls, False, Cut(stop_at, calls, stop_before)) if calls else (stop_at, stop_before, None)


def check(definition: dict[str, Any]) -> list[tuple[str | None, str | None, str]]:
    """(step id, param, sentence) of each problem of the definition's packages (flowyard.definitions)."""
    from .. import nodes

    found: list[tuple[str | None, str | None, str]] = []
    raw = definition.get("packages", [])
    packs = listed(definition, "packages")
    if not isinstance(raw, list) or len(packs) != len(raw) or any(
            not (isinstance(one.get("id"), str) and 0 < len(one["id"]) <= MAX_ID and isinstance(one.get("name"), str)
                 and 0 < len(one["name"].strip()) <= MAX_NAME and isinstance(one.get("folded", False), bool))
            for one in packs):
        return [(None, None, BAD_PACKAGES)]
    ids = package_ids(definition)
    if len({one["name"].strip().lower() for one in packs}) != len(packs) or len(ids) != len(packs):
        found.append((None, None, NAME_TAKEN))
    by_id = {node["id"]: node for node in definition.get("nodes", [])}
    for node in definition.get("nodes", []):
        inside = node.get("package")
        step = nodes.REGISTRY.get(node["type"])
        if inside is not None and (not isinstance(inside, str) or inside not in ids):  # never unhashable (review I4)
            found.append((node["id"], None, UNKNOWN_PACKAGE))
        elif inside is not None and step is not None and (step.is_trigger() or node["type"] in NOT_IN_A_PACKAGE):
            found.append((node["id"], None, NOT_INSIDE))
        if inside is None and node["type"] in (INPUT, OUTPUT):
            found.append((node["id"], None, ENDS_IN_A_PACKAGE))
        if node["type"] in (INPUT, OUTPUT) and is_off(node):  # its items would go nowhere
            found.append((node["id"], None, ENDS_ON))
        chosen = node.get("params", {}).get("package")
        if node["type"] == RUN and chosen not in (None, "") and (not isinstance(chosen, str) or chosen not in ids):
            found.append((node["id"], "package", NO_SUCH_PACKAGE))
    for package_id in sorted(ids):
        if None in ends(definition, package_id):
            found.append((None, None, ONE_INPUT_ONE_OUTPUT))
    for edge in definition.get("edges", []):
        source, target = by_id.get(edge["from"]), by_id.get(edge["to"])
        if source is not None and target is not None and source.get("package") != target.get("package"):
            found.append((edge["to"], None, ACROSS_A_FRAME))
    return found


# --- the run (plan 38, Task 2) ------------------------------------------------------------------------------------

def _way_to(cut: Cut, definition: dict[str, Any], start: str) -> set[str]:
    """The steps on the way to the step of a run that goes to it, by connections turned on."""
    way = loops.reached([cut.step], loops.live(definition), back=True)
    if cut.without and cut.step != start:  # the package's input stays: it shows what it is given
        way.remove(cut.step)
    return way


def given_items(definition: dict[str, Any], package_id: str, cut: Cut | None, pinned: Iterable[str] = ()) -> set[str]:
    """The steps of a package that a call of it gives items to: those that its Package input reaches by connections turned on, or one of those
    `pinned`, which give their data wherever they stand; in a run to one of them (`cut`) only the way to it. Nothing for a package there is not."""
    start, _end = ends(definition, package_id)
    if start is None:
        return set()
    steps = members(definition, package_id)
    inside = steps & loops.reached([start, *pinned], loops.live(definition))
    if cut is not None and cut.step in steps:
        inside &= _way_to(cut, definition, start)
    return inside


def call(parent: Any, package_id: str, items: list[Any], caller: str | None = None) -> list[Any]:
    """Run package: the package's steps walked from its Package input with `items`, in a walk of their own (a package
    sees its input, its own steps and the steps that ran before its call), within the run's deadline and Cancel; what
    reaches its Package output. Its steps' records join those of its earlier calls in `parent` (flush emits them when
    the run ends). A step that fails inside fails Run package with its own sentence; Cancel and the deadline stop the
    run."""
    from . import walk

    definition = parent.definition
    start, _end = ends(definition, package_id)
    if start is None:
        raise StepFailed(NO_SUCH_PACKAGE)
    inside = members(definition, package_id)
    out: list[Any] = []
    # the run's pins and data taken from the last run reach the package's steps too (review of plan 38, I5), in each call
    nested = walk._Walk(definition, dataclasses.replace(parent.context, package_out=out), parent.on_step, dict(parent.reuse))
    nested.by_name = dict(parent.by_name)  # steps["Webhook"] in a package (the owner, 11. 12.: it was empty there)
    nested.stale = set(parent.stale)
    nested.position = max(1, parent.position)  # its time out names its step (review of plan 38)
    joined = parent.package_records.setdefault(package_id, {})
    nested.collectors.append((inside, joined))  # every record of a call joins the package's (as a loop's batches)
    # only what its Package input reaches: a step not wired yet stops nothing (review of plan 38, C1)
    inside = inside & loops.reached([start], definition.get("edges", []))
    cut = parent.cut
    if cut is not None and caller in cut.calls:  # a run to a step of the package: each call only on the way to it
        inside &= _way_to(cut, definition, start)
    nested.members = inside
    ended = nested.walk(walk._order(definition, inside, start) or [], start, items)
    if ended is not None and ended.status == "canceled":
        raise walk._Stop(ended)
    if ended is not None and ended.status == "error":
        raise StepFailed(ended.error_message or NO_SUCH_PACKAGE, **(ended.error_values or {}))
    return out


def flush(parent: Any) -> None:
    """The joined records of the packages' steps, once each, when the run ends (whatever its outcome)."""
    for joined in parent.package_records.values():
        for entry in joined.values():
            parent.emit(entry)
    parent.package_records = {}


def unreached(definition: dict[str, Any]) -> list[tuple[str, str]]:
    """(step id, sentence) of each step of a package its Package input does not reach (unfinished: Save to production
    asks it to be connected; review of plan 38, C1)."""
    found = []
    for package_id in sorted(package_ids(definition)):
        start, _end = ends(definition, package_id)
        if start is None:
            continue
        reached = loops.reached([start], definition.get("edges", []))
        found += [(one, NOT_REACHED_IN_PACKAGE) for one in sorted(members(definition, package_id) - reached)]
    return found
