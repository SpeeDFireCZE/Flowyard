# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a run to a step takes from the last run (spec 2026-11-29-flowyard-run-to-a-step-and-data-steps-
design.md; plan 19, Task 3; the owner: the same data sent on to the next step, no new call).

Of the steps on the way from the start to the chosen step (the chosen one always runs), a step gives
the last run's data instead of running when it ran there (or was skipped) with all its data kept, the
files of its items are still there, it has not changed since (all of it but its place on the canvas,
and the connections into it), and every step the run walks before it was taken too: an expression may
read any step that ran before (review of plan 19, I2), so after the first step that runs again,
everything runs. The start is taken when it is the start the last run had and it did not change: a
Webhook start then needs no new call. Only a run in UAT is taken (the editor's runs)."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import step_versions
from ..engine import loops, packages, walk
from ..models import Execution, ExecutionStep, RunFile, Workflow


def _into(definition: dict[str, Any]) -> dict[str, set[tuple[Any, ...]]]:
    found: dict[str, set[tuple[Any, ...]]] = {}
    for edge in definition.get("edges", []):
        found.setdefault(edge["to"], set()).add((edge["from"], edge["output"], edge["input"], bool(edge.get("disabled"))))
    return found


def _same(old: dict[str, Any] | None, new: dict[str, Any]) -> bool:
    """All of the step but its place: type, version, name (expressions read steps by it), parameters,
    credentials and settings."""
    return old is not None and {key: value for key, value in old.items() if key != "position"} == \
        {key: value for key, value in new.items() if key != "position"}


def file_ids(*data: Any) -> set[str]:
    """The ids of the files the items in `data` carry (lists of items, or {output: items})."""
    found: set[str] = set()
    for one in data:
        for items in (one.values() if isinstance(one, dict) else [one]):
            for item in items if isinstance(items, list) else []:
                for ref in ((item.get("binary") if isinstance(item, dict) else None) or {}).values():
                    if isinstance(ref, dict) and isinstance(ref.get("id"), str):
                        found.add(ref["id"])
    return found


def _whole(step: ExecutionStep) -> bool:
    """All its data were kept (a run keeps a step's data up to a size)."""
    return step.input_shown == step.input_count and all(
        (step.outputs_shown or {}).get(name) == count for name, count in (step.output_counts or {}).items())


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
          actor_id: int | None = None) -> dict[str, dict[str, Any]]:
    """{step id: {input, outputs}} of the steps the run takes from the run `run_id` (a run of the workflow that acted
    for the same person as this one will: _same_hands; anything else takes nothing)."""
    run = db.get(Execution, run_id) if isinstance(run_id, int) and 0 < run_id < 2**63 else None
    if run is None or run.workflow_id != workflow.id or run.environment != "uat" or not run.definition \
            or not _same_hands(run, number, actor_id):
        return {}
    before_now = step_versions.upgrade(run.definition)  # a run of before the update, its steps as they are now (66)
    old_nodes = {node["id"]: node for node in before_now.get("nodes", [])}
    old_into, new_into = _into(before_now), _into(step_versions.upgrade(definition))
    records = {step.node_id: step for step in db.scalars(select(ExecutionStep).where(
        ExecutionStep.execution_id == run.id, ExecutionStep.status.in_(("success", "skipped"))))}
    kept = set(db.scalars(select(RunFile.id).where(RunFile.execution_id == run.id)))
    # a package's step: the calls of its package (they always run again, as the loop below says)
    stop_at, stop_before, _inside = packages.through(step_versions.upgrade(definition), start, stop_at, stop_before)
    members = walk.members_of(definition, start, stop_at, stop_before) or set()  # what the run walks, as the engine
    order = walk._order(definition, members, start) or []
    nodes_by_id = {node["id"]: node for node in definition.get("nodes", [])}
    found: dict[str, dict[str, Any]] = {}
    for node_id in order:
        if node_id == stop_at or nodes_by_id[node_id].get("type") in (loops.LOOP, "runPackage"):
            break  # a loop or a package's call always runs again: its steps' records join its batches (plans 20, 38)
        record = records.get(node_id)
        before = {source for source, *_rest in new_into.get(node_id, set()) if source in members}
        if record is None or not _whole(record) or not _same(old_nodes.get(node_id), nodes_by_id[node_id]) \
                or old_into.get(node_id, set()) != new_into.get(node_id, set()) or not before <= set(found) \
                or (node_id == start and run.start_node_id != start) \
                or not file_ids(record.input or [], record.outputs or {}) <= kept:
            break  # this one runs again, and so does everything the run walks after it
        found[node_id] = {"input": record.input or [], "outputs": record.outputs or {}, "status": record.status,
                          "error": record.error}
    return found
