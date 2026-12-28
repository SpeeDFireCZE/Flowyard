# SPDX-License-Identifier: AGPL-3.0-or-later
"""The preview of a field's value (spec 2026-11-29-flowyard-regex-and-step-data-design.md; plan 18):
what its `{{ }}` give for the first item of a step's input in a run of the workflow, with the outputs of
the steps that ran before it, as the run recorded them (the data a record keeps), in the same
sandbox and with the same limits as a run. A run of another workflow is not found. For an editor of the workflow: the
preview is the editor's, and it runs the server's time.

The run is the last one, the workflow the one in the editor now (Now): a step added since gets what the steps before it
gave, a renamed one is read by its new name, a pinned one gives its pin - as its window's Input shows beside it (audit of
24. 12. 2026: the preview told of another workflow)."""
from __future__ import annotations

import contextlib
import dataclasses
import json
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from .. import nodes, workflows
from .. import variables as project_vars
from ..engine import StepFailed, links, loops
from ..engine import items as item_tools
from ..engine.expressions import ExpressionError, SafeMapping, default_engine
from ..i18n import translate, translate_with
from ..i18n_keys import N_
from ..models import Execution, ExecutionStep, PinnedStep, utcnow
from ..projects import FieldProblem, Invalid, NotFound, by_id

MAX_VALUE = 10_000  # characters, as a field's (definitions.MAX_TEXT)
MAX_SHOWN = 2000
AT_ONCE = 4  # previews of a person that may wait for each other; the editor asks for one after another
TOO_LONG = N_("The result is shown for a value of at most {count} characters.")
TOO_MANY = N_("Too many previews at once: try again in a while.")
_asking: dict[int, tuple[threading.Lock, int]] = {}  # by person: held by the preview worked out, how many asked
_guard = threading.Lock()


@contextlib.contextmanager
def _turn(person_id: int) -> Iterator[None]:
    """One preview of a person is worked out at a time (audit of 24. 12.: a dozen slow ones held the whole server)."""
    with _guard:
        turn, asked = _asking.get(person_id, (threading.Lock(), 0))
        if asked >= AT_ONCE:
            raise Invalid([FieldProblem("expression", TOO_MANY)])
        _asking[person_id] = turn, asked + 1
    try:
        with turn:
            yield
    finally:
        with _guard:
            turn, asked = _asking.pop(person_id)
            if asked > 1:
                _asking[person_id] = turn, asked - 1


def _shown(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= MAX_SHOWN else text[:MAX_SHOWN] + "…"


@dataclasses.dataclass(frozen=True)
class Now:
    """The workflow in the editor as far as the step reads it: the connections into it, (step, its output), in the
    order the engine joins them, and the names of the steps by their ids."""

    into: Sequence[tuple[str, str]]
    names: Mapping[str, str]


def _as_it_ran(definition: dict[str, Any], node_id: str) -> Now:
    """The same of the workflow a run ran (the tab Runs): the step's inputs in their order, the connections in theirs."""
    here = {node.get("id"): node for node in definition.get("nodes", [])}
    kind = nodes.REGISTRY.get((here.get(node_id) or {}).get("type"))
    inputs = list(kind.inputs) if kind else []
    into = [edge for edge in definition.get("edges", [])
            if edge.get("to") == node_id and not edge.get("disabled") and edge.get("input") in inputs and edge["input"] != "back"]
    into.sort(key=lambda edge: inputs.index(edge["input"]))
    return Now([(edge["from"], edge["output"]) for edge in into], {one: node.get("name") for one, node in here.items()})


class _NoVariables(SafeMapping):
    """`vars` for somebody given only the workflow: asking for one says they are not theirs, as a run of theirs."""

    __slots__ = ()

    def _refuse(self) -> Any:
        raise ExpressionError(translate(project_vars.NOT_THEIRS["read"]))

    def __getitem__(self, name: str) -> Any:
        return self._refuse()

    def __iter__(self) -> Any:
        return self._refuse()

    def __len__(self) -> int:
        return self._refuse()


Gave = Callable[[str], Mapping[str, list[Any]]]  # a step's id -> its outputs


def _linked(definition: dict[str, Any], steps: Sequence[ExecutionStep], pins: Mapping[str, Any]) -> Gave:
    """What the steps gave, each item knowing which it was made of, as the run of this definition had them (engine/links.py)."""
    made: dict[str, dict[str, list[Any]]] = {}
    for step in steps:
        given = [one for source, output in _as_it_ran(definition, step.node_id).into for one in made.get(source, {}).get(output, [])]
        if len(given) != step.input_count:  # cut in the records, or pinned since: their numbers say nothing
            given = []
        outputs, made_of = (pins[step.node_id], None) if step.node_id in pins else (step.outputs or {}, step.made_of)
        made[step.node_id] = links.again(outputs, given, made_of)
    alone = {node_id: links.again(outputs, [], None) for node_id, outputs in pins.items() if node_id not in made}
    return {**alone, **made}.__getitem__


def _as_kept(steps: Sequence[ExecutionStep], pins: Mapping[str, Any]) -> Gave:
    """The same as the run's records have it, each read when it is asked for."""
    records = {step.node_id: step for step in steps}
    return lambda node_id: pins[node_id] if node_id in pins else records[node_id].outputs or {}


def _outputs(steps: Sequence[ExecutionStep], pins: Mapping[str, Any], gave: Gave, now: Now, *, before: int) -> Iterator[tuple[str, list[Any]]]:
    """(step's id, the items an expression reads under its name) of the steps that ran before the position `before`, and
    of the pinned ones of the workflow now: a pin overrides what the step gave."""
    for step in steps:
        if step.position < before and step.node_id not in pins:
            yield step.node_id, item_tools.by_name(step.node_type, gave(step.node_id), step.status == "skipped")
    kinds = {step.node_id: step.node_type for step in steps}
    for node_id in pins:
        if node_id in now.names:
            yield node_id, item_tools.by_name(kinds.get(node_id), gave(node_id), False)


def _input(steps: Sequence[ExecutionStep], pins: Mapping[str, Any], gave: Gave, now: Now) -> list[Any] | None:
    """The items a step that did not run would get from the steps before it; None when none of them gave anything there."""
    there = {*pins, *(step.node_id for step in steps if step.status in ("success", "skipped"))}
    found = [gave(one).get(output, []) for one, output in now.into if one in there]
    return [item for items in found for item in items] if found else None


def _of_other_batches(definition: dict[str, Any], node_id: str) -> set[str]:
    """The steps (their ids) of the loops the step stands behind: what they gave is of batches that ended."""
    forward = loops.forward(definition)
    bodies = [loops.body(one, forward) for one in loops.loop_ids(definition)]
    return {one for body in bodies if node_id not in body for one in body}


def preview(db: Session, viewer: Any, workflow_id: int, *, value: Any, run_id: int | None, node_id: str,
            now: Now | None = None) -> dict[str, Any]:
    """{"ran": whether there is an input to show it for, "result": the text it gives, "error": why not}. `now`: the
    editor's workflow, with the pins kept for it; without it the one the run ran. `run_id` None: nothing ran yet, the
    pins alone may give an input."""
    # Only who edits the step needs it: a preview runs the server's time (review of plan 18, I2).
    workflow = workflows.get_as(db, viewer, workflow_id, "editor")
    written = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if len(written) > MAX_VALUE:
        raise Invalid([FieldProblem("expression", TOO_LONG, {"count": MAX_VALUE})])
    run = by_id(db, Execution, run_id)
    if (run is None and run_id is not None) or (run is not None and run.workflow_id != workflow.id):
        raise NotFound()
    of_origin = "origin" in written
    by_name = of_origin or "steps" in written  # else the other steps' outputs are not read: a run holds megabytes of them
    steps = db.scalars(select(ExecutionStep).options(defer(ExecutionStep.input), defer(ExecutionStep.log),
                                                     *([] if by_name else [defer(ExecutionStep.outputs)]))
                       .where(ExecutionStep.execution_id == run.id).order_by(ExecutionStep.position)).all() if run else []
    pins = {} if now is None else {row.node_id: row.outputs for row in db.scalars(
        select(PinnedStep).where(PinnedStep.workflow_id == workflow.id, PinnedStep.node_id != node_id))}
    definition = run.definition or {} if run else {}
    now = now or _as_it_ran(definition, node_id)
    this = next((step for step in steps if step.node_id == node_id), None)
    gave = _linked(definition, steps, pins) if of_origin else _as_kept(steps, pins)
    # not run yet: what the steps before it gave (review of plan 26, M4)
    before = _input(steps, pins, gave, now) if this is None or of_origin else None
    given, position = (before, len(steps)) if this is None else (this.input or [], this.position)
    if given is None:
        return {"ran": False, "result": None, "error": None}
    first = given[0] if given else {"json": {}}
    others = {now.names[one]: item_tools.data_of(items) for one, items in _outputs(steps, pins, gave, now, before=position)
              if one in now.names} if by_name else {}
    itself = before[0] if before and dict(before[0]) == first else first  # as the steps before it gave it
    stale = {now.names[one] for one in _of_other_batches(definition, node_id) if one in now.names} if of_origin else ()
    environment = run.environment if run else "uat"
    context = {"json": first.get("json", {}), "binary": item_tools.files_of(first), "index": 0,
               "items": item_tools.data_of(given), "steps": others, "origin": links.Origins(itself, others, stale),
               "workflow": {"id": workflow.id, "name": workflow.name},
               "execution": {"id": run.id if run else None, "environment": environment,
                             "started_at": ((run.started_at or run.queued_at) if run else utcnow()).isoformat()},
               "now": utcnow(),
               # as now (plan 39), for somebody of the project (the owner, 13. 12.)
               "vars": (project_vars.read(db, workflow.project_id, [], environment)
                        if project_vars.open_to(db, viewer, workflow.project_id) else _NoVariables())}
    person = viewer.id  # read before: after the rollback it would be read again
    db.rollback()  # its connection goes back: the expression may take its time, and needs nothing more of the database
    try:
        with _turn(person):
            return {"ran": True, "result": _shown(default_engine.evaluate(value, context)), "error": None}
    except (ExpressionError, StepFailed) as error:
        said = translate_with(error.message, None, **error.values) if isinstance(error, StepFailed) else str(error)
        return {"ran": True, "result": None, "error": said[:500]}
