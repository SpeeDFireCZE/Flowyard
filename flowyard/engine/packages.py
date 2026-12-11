# SPDX-License-Identifier: AGPL-3.0-or-later
"""Packages of steps (plan 38; spec 2026-12-04-flowyard-step-packages-design.md): a package is drawn once as a frame
on the canvas and called from the flow by Run package. In the definition: `packages` ([{"id", "name", "folded"}])
and a step's `package` (the id of the one it is in). A package has one Package input and one Package output, its steps
connect only among themselves, it holds no start, Loop or Approval, and packages never call each other in a circle.
The check of a definition and the engine read packages through this module."""
from __future__ import annotations

import dataclasses
from typing import Any

from ..i18n_keys import N_

INPUT, OUTPUT, RUN = "packageInput", "packageOutput", "runPackage"
MAX_ID, MAX_NAME = 64, 60
NOT_IN_A_PACKAGE = ("loop", "approval", "formWait", RUN)  # and every start (a trigger); no package inside one (v1)
BAD_PACKAGES = N_("A workflow's packages each have an id and a name of 1 to 60 characters.")
NAME_TAKEN = N_("Two packages have the same name.")
UNKNOWN_PACKAGE = N_("This step names a package the workflow does not have.")
ONE_INPUT_ONE_OUTPUT = N_("A package has one Package input and one Package output.")
ACROSS_A_FRAME = N_("A connection leads into or out of a package: Run package calls it.")
NOT_INSIDE = N_("A package holds no start, Loop or Approval.")
NO_SUCH_PACKAGE = N_("Choose a package of this workflow.")
CIRCLE = N_("These packages call each other in a circle.")
ENDS_IN_A_PACKAGE = N_("Package input and Package output live only in a package.")
NOT_REACHED_IN_PACKAGE = N_("Package input does not reach this step: connect it inside its package.")
ENDS_ON = N_("A package's input and output are never turned off.")


def listed(definition: dict[str, Any]) -> list[dict[str, Any]]:
    found = definition.get("packages")
    return [one for one in found if isinstance(one, dict)] if isinstance(found, list) else []


def package_ids(definition: dict[str, Any]) -> set[str]:
    return {one["id"] for one in listed(definition) if isinstance(one.get("id"), str)}


def members(definition: dict[str, Any], package_id: str) -> set[str]:
    return {node["id"] for node in definition.get("nodes", []) if node.get("package") == package_id}


def ends(definition: dict[str, Any], package_id: str) -> tuple[str | None, str | None]:
    """(its Package input's id, its Package output's id); None for one it does not have exactly once."""
    inside = [node for node in definition.get("nodes", []) if node.get("package") == package_id]
    found = [[node["id"] for node in inside if node.get("type") == kind] for kind in (INPUT, OUTPUT)]
    return tuple(one[0] if len(one) == 1 else None for one in found)  # type: ignore[return-value]


def called(definition: dict[str, Any], node_ids: set[str]) -> set[str]:
    """The packages the Run package steps among `node_ids` call."""
    return {str((node.get("params") or {}).get("package") or "") for node in definition.get("nodes", [])
            if node.get("id") in node_ids and node.get("type") == RUN} - {""}


Cut = tuple[frozenset[str], frozenset[str], str | None]  # its steps to go to, the calls cut so, the step left out


def through(definition: dict[str, Any], start: str, stop_at: str | None,
            stop_before: bool = False) -> tuple[str | frozenset[str] | None, bool, dict[str, Cut] | None]:
    """A run to a step of a package (the owner, 11. 12.: a run to the package's input said no start leads there) goes
    to every Run package that calls it (turned on, reached by connections turned on; through the packages that call
    those, if it is in a package itself), and each of those calls only to the step: whichever call the items take
    reaches it, and none goes past it (code review of 1.2.1: one call chosen by its distance got nothing behind an IF).
    (the calls the run goes to, False, {package: Cut}); for a step of no package as given, None."""
    from .walk import _reachable

    by_id = {node["id"]: node for node in definition.get("nodes", []) if isinstance(node.get("id"), str)}
    if stop_at is None or not (by_id.get(stop_at) or {}).get("package"):
        return stop_at, stop_before, None
    edges = [edge for edge in definition.get("edges", []) if not edge.get("disabled")]
    reached, outer, cuts = _reachable(start, edges), set(), {}

    def enter(step: str, seen: frozenset[str]) -> bool:
        package_id = by_id[step].get("package")
        if not package_id:
            if step in reached:
                outer.add(step)
            return step in reached
        entry, _end = ends(definition, package_id)
        if package_id in seen or entry is None or step not in _reachable(entry, edges):
            return False
        callers = [one["id"] for one in by_id.values() if one.get("type") == RUN
                   and (one.get("params") or {}).get("package") == package_id
                   and (one.get("settings") or {}).get("disabled") is not True]  # one turned off calls nothing
        calls = frozenset(one for one in callers if enter(one, seen | {package_id}))
        if calls:
            steps, cut, _left_out = cuts.get(package_id, (frozenset(), frozenset(), None))
            cuts[package_id] = (steps | {step}, cut | calls, None)
        return bool(calls)

    if not enter(stop_at, frozenset()):
        return stop_at, stop_before, None
    if stop_before:  # without the step; its package's input still runs, and shows what it is given
        steps, cut, _left_out = cuts[by_id[stop_at]["package"]]
        cuts[by_id[stop_at]["package"]] = (steps, cut, stop_at)
    return frozenset(outer), False, cuts


def _circle(definition: dict[str, Any], ids: set[str]) -> bool:
    calls = {one: called(definition, members(definition, one)) & ids for one in ids}
    state: dict[str, int] = {}

    def visit(one: str) -> bool:
        state[one] = 1
        for other in calls[one]:
            if state.get(other) == 1 or (other not in state and visit(other)):
                return True
        state[one] = 2
        return False

    return any(one not in state and visit(one) for one in ids)


def check(definition: dict[str, Any]) -> list[tuple[str | None, str | None, str]]:
    """(step id, param, sentence) of each problem of the definition's packages (flowyard.definitions)."""
    from .. import nodes

    found: list[tuple[str | None, str | None, str]] = []
    raw = definition.get("packages", [])
    packs = listed(definition)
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
        if node["type"] in (INPUT, OUTPUT) and isinstance(node.get("settings"), dict) \
                and node["settings"].get("disabled") is True:  # its items would go nowhere (review of plan 38)
            found.append((node["id"], None, ENDS_ON))
        chosen = (node.get("params") or {}).get("package") if isinstance(node.get("params"), dict) else None
        if node["type"] == RUN and chosen not in (None, "") and (not isinstance(chosen, str) or chosen not in ids):
            found.append((node["id"], "package", NO_SUCH_PACKAGE))
    for package_id in sorted(ids):
        if None in ends(definition, package_id):
            found.append((None, None, ONE_INPUT_ONE_OUTPUT))
    for edge in definition.get("edges", []):
        source, target = by_id.get(edge["from"]), by_id.get(edge["to"])
        if source is not None and target is not None and source.get("package") != target.get("package"):
            found.append((edge["to"], None, ACROSS_A_FRAME))
    if _circle(definition, ids):
        found.append((None, None, CIRCLE))
    return found


# --- the run (plan 38, Task 2) ------------------------------------------------------------------------------------

def call(parent: Any, package_id: str, items: list[Any], caller: str | None = None) -> list[Any]:
    """Run package: the package's steps walked from its Package input with `items`, in a walk of their own (a package
    sees its input, its own steps and the steps that ran before its call), within the run's deadline and Cancel; what
    reaches its Package output. Its steps' records join those of its earlier calls in `parent` (flush emits them when
    the run ends). A step that fails inside fails Run package with its own sentence; Cancel and the deadline stop the
    run."""
    from . import StepFailed, walk

    definition = parent.definition
    start, _end = ends(definition, package_id)
    if start is None:
        raise StepFailed(NO_SUCH_PACKAGE)
    inside = members(definition, package_id)
    out: list[Any] = []
    # the run's pins and data taken from the last run reach the package's steps too (review of plan 38, I5)
    nested = walk._Walk(definition, dataclasses.replace(parent.context, package_out=out), parent.on_step, parent.reuse)
    nested.inside_stop = getattr(parent, "inside_stop", None)  # a run to a step of a package (through)
    nested.by_name = dict(parent.by_name)  # steps["Webhook"] in a package (the owner, 11. 12.: it was empty there)
    nested.position = max(1, parent.position)  # its time out names its step (review of plan 38)
    # one store for the whole run: a package called in a package keeps its records there too (they were lost: only the
    # run's own walk is flushed; found 11. 12.)
    nested.package_records = parent.__dict__.setdefault("package_records", {})
    joined = nested.package_records.setdefault(package_id, {})
    nested.collectors.append((inside, joined))  # every record of a call joins the package's (as a loop's batches)
    # only what its Package input reaches: a step not wired yet stops nothing (review of plan 38, C1)
    inside = inside & (walk._reachable(start, definition.get("edges", [])) | {start})
    cut = (nested.inside_stop or {}).get(package_id)
    if cut is not None and caller in cut[1]:  # a run to a step of the package: each call only on the way to it,
        live = [edge for edge in definition.get("edges", []) if not edge.get("disabled")]  # by connections turned on
        inside &= set().union(*(walk._reaching(one, live) for one in cut[0]))
        if cut[2] is not None and cut[2] != start:  # before the step; the package's input shows what it is given
            inside.discard(cut[2])
    order = walk._order(definition, inside, start) or []
    by_id = {node["id"]: node for node in definition.get("nodes", [])}
    ended = nested.walk(order, {}, definition.get("edges", []), inside, by_id, start, items)
    if ended is not None and ended.status == "canceled":
        raise walk._Stop(ended)
    if ended is not None and ended.status == "error":
        raise StepFailed(ended.error_message or NO_SUCH_PACKAGE, **(ended.error_values or {}))
    return out


def flush(parent: Any) -> None:
    """The joined records of the packages' steps, once each, when the run ends (whatever its outcome)."""
    for joined in parent.__dict__.pop("package_records", {}).values():
        for entry in joined.values():
            parent.emit(entry)


def unreached(definition: dict[str, Any]) -> list[tuple[str, str]]:
    """(step id, sentence) of each step of a package its Package input does not reach (unfinished: Save to production
    asks it to be connected; review of plan 38, C1)."""
    from .walk import _reachable

    found = []
    for package_id in sorted(package_ids(definition)):
        start, _end = ends(definition, package_id)
        if start is None:
            continue
        reached = _reachable(start, definition.get("edges", [])) | {start}
        found += [(one, NOT_REACHED_IN_PACKAGE) for one in sorted(members(definition, package_id) - reached)]
    return found
