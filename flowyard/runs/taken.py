# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a run to a step takes from the last run (spec 2026-11-29-flowyard-run-to-a-step-and-data-steps-
design.md; plan 19, Task 3; the owner: the same data sent on to the next step, no new call).

Of the steps on the way from the start to the chosen step (the chosen one always runs), a step gives
the last run's data instead of running when it ran there (or was skipped) with all its data kept, the
files of its items are that run's, it has not changed since (all of it but its place on the canvas,
and the connections into it), the start still leads to every step that gave it items, it was neither
pinned there nor left out for a pin (audit of 24. 12.: Unpin did not unpin), nothing else is pinned to
it now than what it gave (review of plan 99: what came after it was taken too, made of the other data),
and every step the run walks before it was taken too: an expression may read any step that ran before
(review of plan 19, I2), so after the first step that runs again, everything runs. The start is taken
when it is the start the last run had and it did not change: a Webhook start then needs no new call.
Only a run in UAT is taken (the editor's runs)."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import step_versions, strict_json
from ..engine import loops, packages, walk
from ..models import Execution, ExecutionStep, RunFile, Workflow
from ..projects import by_id
from . import run_files


def _into(definition: dict[str, Any]) -> dict[str, list[tuple[Any, ...]]]:
    """The connections into each step, by its inputs, in their own order: so the items come."""
    found: dict[str, list[tuple[Any, ...]]] = {}
    for edge in sorted(definition.get("edges", []), key=lambda edge: edge["input"]):
        found.setdefault(edge["to"], []).append((edge["from"], edge["output"], edge["input"], bool(edge.get("disabled"))))
    return found


def _same(old: dict[str, Any] | None, new: dict[str, Any]) -> bool:
    """All of the step but its place: type, version, name (expressions read steps by it), parameters,
    credentials and settings."""
    return old is not None and strict_json.same_after_a_browser({**old, "position": None}, {**new, "position": None})


def _whole(step: ExecutionStep) -> bool:
    """All its data were kept (a run keeps a step's data up to a size)."""
    return step.input_shown == step.input_count and all(
        (step.outputs_shown or {}).get(name) == count for name, count in (step.output_counts or {}).items())


def _gave(step: ExecutionStep, outputs: dict[str, Any]) -> bool:
    """Whether `outputs` are what the step gave there; a file is the same by its id, whatever else the page knows of it."""
    def bare(given: dict[str, Any]) -> dict[str, Any]:
        ids = {one: {"id": one} for one in run_files.ids_of(given)}
        return {name: run_files.with_files(items, ids) for name, items in given.items()}

    return strict_json.same_after_a_browser(bare(step.outputs or {}), bare(outputs))


def _same_hands(run: Execution, number: int | None, actor_id: int | None) -> bool:
    """Whether a run now (of the version `number`, or of `actor_id`'s own content) may take the data of `run`: a run
    acts for who saved its version, or for who started their own content (calls.acts_for), and its steps work with
    that person's credentials. So a version's run takes only from a run of the same version (never from somebody's
    own content, where any step's data may be pinned: security audit of 12. 12., an editor's pinned data went through
    the author's credential), and one's own content from one's own runs and from a version's."""
    if number is not None:
        return run.version_number == number
    return run.version_number is not None or (actor_id is not None and run.triggered_by == actor_id)


def taken(db: Session, workflow: Workflow, definition: dict[str, Any], start: str, stop_at: str,
          run_id: Any, stop_before: bool = False, *, number: int | None = None,
          actor_id: int | None = None, pins: dict[str, dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """{step id: {input, outputs}} of the steps the run takes from the run `run_id` (a run of the workflow from the same
    start that acted for the same person as this one will: _same_hands; anything else takes nothing). `pins`: the editor's now
    (beside_pins.checked_pins)."""
    run = by_id(db, Execution, run_id)
    if run is None or run.workflow_id != workflow.id or run.environment != "uat" or not run.definition \
            or run.start_node_id != start or not _same_hands(run, number, actor_id):
        return {}
    before, definition = map(step_versions.upgrade, (run.definition, definition))  # steps of before as now (plan 66)
    old_nodes = {node["id"]: node for node in before.get("nodes", [])}
    old_into, new_into = _into(before), _into(definition)
    records = {step.node_id: step for step in db.scalars(select(ExecutionStep).where(
        ExecutionStep.execution_id == run.id, ExecutionStep.status.in_(("success", "skipped"))))}
    # also those deleted since (plan 90): a step that reads one says so, and nothing before it runs again
    kept = set(db.scalars(select(RunFile.id).where(RunFile.execution_id == run.id)))
    # a package's step: the calls of its package (they always run again, as the loop below says)
    stop_at, stop_before, _cut = packages.through(definition, start, stop_at, stop_before)
    members = walk.members_of(definition, start, stop_at, stop_before) or set()  # what the run walks, as the engine
    order = walk._order(definition, members, start) or []
    nodes_by_id = {node["id"]: node for node in definition.get("nodes", [])}
    found: dict[str, dict[str, Any]] = {}
    for node_id in order:  # until one runs again: everything the run walks after it runs again too
        node, record, into = nodes_by_id[node_id], records.get(node_id), new_into.get(node_id, [])
        if node_id == stop_at or node.get("type") in (loops.LOOP, packages.RUN):
            break  # a loop or a package's call always runs again: its steps' records join its batches (plans 20, 38)
        if record is None or record.times == 0 or not _whole(record):
            break  # it did not run there, gave what was pinned, or not all of its data were kept
        if not _same(old_nodes.get(node_id), node) or old_into.get(node_id, []) != into:
            break  # it changed since, or the connections into it
        sources = {source for source, _output, _input, is_off in into if not is_off}
        if (sources & records.keys()) - members:
            break  # it got items of a step there that the start no longer leads to
        if pins and node_id in pins and not _gave(record, pins[node_id]["outputs"]):
            break  # other data are pinned to it now
        if not run_files.ids_of(record.input or [], record.outputs or {}) <= kept:
            break  # a file of its items is not of that run
        found[node_id] = {"input": record.input or [], "outputs": record.outputs or {}, "status": record.status,
                          "error": record.error, "made_of": record.made_of}
    return found
