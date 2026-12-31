# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a step got in a run, for the previews (preview.py): its items out of the run's records, and what an expression reads for each of
them: the other steps by their names, a loop's batch (batches.py), the item it was made of (engine/links.py).

The run is the last one, the workflow the one in the editor now (Now): a step added since gets what the steps before it gave, a renamed one is
read by its new name, a pinned one gives its pin - as its window's Input shows beside it (audit of 24. 12. 2026: the preview told of another
workflow). First what is needed is read (read()); then the connection goes back, and the rest needs the database no more (of_step())."""
from __future__ import annotations

import dataclasses
import functools
import itertools
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import Any

from sqlalchemy import Text, cast, func, select
from sqlalchemy.orm import Session

from .. import nodes, workflows
from .. import variables as project_vars
from ..engine import items as item_tools
from ..engine import links, loops
from ..engine.expressions import ExpressionError, SafeMapping
from ..i18n import translate
from ..i18n_keys import N_
from ..models import Execution, ExecutionStep, PinnedStep, utcnow
from ..projects import FieldProblem, Invalid, NotFound, by_id
from . import counting
from .batches import Gave, Loops, Place, grouped, size_in, worked_out

MOST_READ, MOST_ITEMS = 50 * 2**20, 300_000  # letters of the steps' data, as the database keeps them, and items: one takes 700 bytes at least
TOO_MUCH = N_("This run keeps too much data to show the result here.")
# A text in an expression, one nobody closed to the end: read from each of its quotes again, it held the whole server for seconds
QUOTED = r""""(?:[^"\\]|\\[\s\S])*+(?:"|\\?\Z)|'(?:[^'\\]|\\[\s\S])*+(?:'|\\?\Z)"""
_SIGNS = re.compile(rf"{QUOTED}|[(\[{{)\]}}]")
_WORDS = re.compile(rf"{QUOTED}|(?<![.\w])(json|binary|index|items)\b|(?<![.\w])(steps|origin)\b(?:\s*(?:\[\s*({QUOTED})\s*\]|\.\s*(\w+)))?")


# --- what expressions read ------------------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Reads:
    """What the expressions of some texts read: of `json`, `binary`, `index` and `items` which (`words`), and the steps they name behind
    `steps` and `origin`, "" for a name that is worked out."""

    words: Collection[str] = frozenset()
    steps: Collection[str] = frozenset()
    origin: Collection[str] = frozenset()

    @property
    def nothing(self) -> bool:
        return not (self.words or self.steps or self.origin)


def reads(value: Any) -> Reads:
    """Of a value with texts in it. A word in quotes, beside the expressions, or behind a dot is no question."""
    words, named = set(), {"steps": set(), "origin": set()}
    for word, which, quoted, name in (found for text in _texts(value) for one in _expressions(text) for found in _WORDS.findall(one)):
        if word:
            words.add(word)
        elif which:
            named[which].add(re.sub(r"\\(.)", r"\1", quoted[1:-1]) if quoted else name)
    return Reads(words, named["steps"], named["origin"])


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, dict)):
        for one in value.values() if isinstance(value, dict) else value:
            yield from _texts(one)


def _expressions(text: str) -> Iterator[str]:
    """The {{ }} of a text as Jinja reads them: one ends at braces that stand in no text and close nothing within it."""
    end = 0
    while (start := text.find("{{", end)) >= 0:
        open_ones, end = 0, len(text)
        for sign in _SIGNS.finditer(text, start + 2):
            if sign[0] in ("(", "[", "{"):
                open_ones += 1
            elif sign[0] == "}" and not open_ones and text.startswith("}}", sign.start()):
                end = sign.end() + 1
                break
            elif sign[0] in (")", "]", "}"):
                open_ones = max(0, open_ones - 1)
        yield text[start:end]


# --- what the database has ------------------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Now:
    """The workflow in the editor as far as the step reads it: the connections into it, (step, its output), in the
    order the engine joins them, and the names of the steps by their ids."""

    into: Sequence[tuple[str, str]]
    names: Mapping[str, str]


@dataclasses.dataclass(frozen=True)
class Step:
    """A step's record, as far as a preview reads it. `outputs`: None when nothing asks for them."""

    node_id: str
    node_type: str
    status: str
    position: int
    times: int
    input_count: int
    output_counts: Mapping[str, int]
    outputs_shown: Mapping[str, int]
    outputs: Mapping[str, list[Any]] | None = None
    made_of: Mapping[str, Any] | None = None
    batch_size: int | None = None  # of a loop, where an expression gave it


@dataclasses.dataclass(frozen=True)
class Read:
    """All that a preview needs of the database. `got`: the items of the step itself, None when it did not run; `alike`: what every item
    of it reads; `linked`: whether anything asks which item was made of which."""

    node_id: str
    definition: dict[str, Any]
    steps: Sequence[Step]
    got: list[Any] | None
    pins: Mapping[str, Mapping[str, list[Any]]]
    now: Now
    alike: Mapping[str, Any]
    asks: Reads
    linked: bool

    @functools.cached_property
    def counts(self) -> dict[str, Mapping[str, int]]:
        """How many items each of the steps gave to each output, those the records did not keep too."""
        counts = {step.node_id: step.output_counts for step in self.steps}
        return counts | {one: {output: len(items) for output, items in outputs.items()} for one, outputs in self.pins.items()}

    @functools.cached_property
    def loops(self) -> Loops:
        return Loops(self.definition, {step.node_id: step.times for step in self.steps},
                     {step.node_id: step.batch_size for step in self.steps if step.batch_size is not None})

    @functools.cached_property
    def this(self) -> Step | None:
        return next((step for step in self.steps if step.node_id == self.node_id), None)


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


def read(db: Session, viewer: Any, workflow_id: int, asks: Reads, run_id: int | None, node_id: str, now: Now | None) -> Read:
    """`now`: the editor's workflow, with the pins kept for it; without it the one the run ran."""
    # Only who edits the step needs it: a preview runs the server's time (review of plan 18, I2).
    workflow = workflows.get_as(db, viewer, workflow_id, "editor")
    run = by_id(db, Execution, run_id)
    if (run is None and run_id is not None) or (run is not None and run.workflow_id != workflow.id):
        raise NotFound()
    pins = {} if now is None else {row.node_id: row.outputs for row in db.scalars(
        select(PinnedStep).where(PinnedStep.workflow_id == workflow.id, PinnedStep.node_id != node_id))}
    definition = run.definition or {} if run else {}
    now = now or as_it_ran(definition, node_id)
    environment = run.environment if run else "uat"
    alike = {"workflow": {"id": workflow.id, "name": workflow.name},
             "execution": {"id": run.id if run else None, "environment": environment,
                           "started_at": ((run.started_at or run.queued_at) if run else utcnow()).isoformat()},
             "now": utcnow(),
             # as now (plan 39), for somebody of the project (the owner, 13. 12.)
             "vars": (project_vars.read(db, workflow.project_id, [], environment)
                      if project_vars.open_to(db, viewer, workflow.project_id) else _NoVariables())}
    # which batch an item was in is told by what it was made of
    linked = bool(asks.origin) or bool(loops.loop_ids(definition) and (asks.steps or {"index", "items"} & set(asks.words)))
    steps, got = _steps(db, run, node_id, now, asks, linked) if run else ([], None)
    return Read(node_id, definition, steps, got, pins, now, alike, asks, linked)


def _steps(db: Session, run: Execution, node_id: str, now: Now, asks: Reads, linked: bool) -> tuple[list[Step], list[Any] | None]:
    """The records of the run, with the data of those alone that are read: a run holds megabytes of them; and the items of the step itself."""
    here = ExecutionStep.execution_id == run.id
    steps = [Step(*row) for row in db.execute(select(
        ExecutionStep.node_id, ExecutionStep.node_type, ExecutionStep.status, ExecutionStep.position, ExecutionStep.times, ExecutionStep.input_count,
        ExecutionStep.output_counts, ExecutionStep.outputs_shown).where(here).order_by(ExecutionStep.position))]
    if by_expression := worked_out(run.definition or {}):
        sizes = {node: size_in(console) for node, console in db.execute(
            select(ExecutionStep.node_id, ExecutionStep.log).where(here, ExecutionStep.node_id.in_(by_expression)))}
        steps = [dataclasses.replace(step, batch_size=sizes.get(step.node_id)) for step in steps]
    ran = any(step.node_id == node_id for step in steps)
    got = db.scalar(select(ExecutionStep.input).where(here, ExecutionStep.node_id == node_id)) or [] if ran else None
    needed = _needed(run.definition or {}, now, asks, linked, {node_id} if ran else {source for source, _output in now.into})
    wanted = {step.node_id: sum(step.outputs_shown.values()) for step in steps if step.node_id != node_id and (needed is None or step.node_id in needed)}
    if not wanted:
        return steps, got
    here = here & ExecutionStep.node_id.in_(wanted)
    if sum(wanted.values()) > MOST_ITEMS or db.scalar(select(func.sum(func.length(cast(ExecutionStep.outputs, Text)))).where(here)) > MOST_READ:
        raise Invalid([FieldProblem("expression", TOO_MUCH)])
    data = {row.node_id: row for row in db.execute(select(ExecutionStep.outputs, ExecutionStep.made_of, ExecutionStep.node_id).where(here))}
    return [dataclasses.replace(step, outputs=data[step.node_id].outputs or {}, made_of=data[step.node_id].made_of) if step.node_id in data else step
            for step in steps], got


def _needed(definition: dict[str, Any], now: Now, asks: Reads, linked: bool, ends: set[str]) -> set[str] | None:
    """The steps whose data are read, by their ids; None for all of them: a name is worked out, or nobody knows it. `ends`: the step itself, or
    those before one that did not run, whose items it would get."""
    asked = {*asks.steps, *asks.origin}
    named = {one for one, name in now.names.items() if name in asked}
    if len(named) < len(asked):
        return None
    return loops.reached(ends | named, loops.forward(definition), back=True) if linked else ends | named


def as_it_ran(definition: dict[str, Any], node_id: str) -> Now:
    """The same of the workflow a run ran (the tab Runs): the step's inputs in their order, the connections in theirs."""
    here = {node.get("id"): node for node in definition.get("nodes", [])}
    kind = nodes.REGISTRY.get((here.get(node_id) or {}).get("type"))
    inputs = list(kind.inputs) if kind else []
    into = [edge for edge in definition.get("edges", [])
            if edge.get("to") == node_id and not edge.get("disabled") and edge.get("input") in inputs and edge["input"] != "back"]
    into.sort(key=lambda edge: inputs.index(edge["input"]))
    return Now([(edge["from"], edge["output"]) for edge in into], {one: node.get("name") for one, node in here.items()})


# --- put together, without the database -----------------------------------------------------------------------------------

def linked(run: Read) -> Gave:
    """What the steps gave, each item knowing which it was made of, as the run had them (engine/links.py); UNTOLD where the records do not
    say it: of what they left out, and of what an older version kept."""
    made: dict[str, dict[str, list[Any]]] = {}
    for step in run.steps:
        if step.outputs is None:
            continue
        came = [(made.get(source, {}).get(output, []), run.counts.get(source, {}).get(output, 0)) for source, output in as_it_ran(run.definition, step.node_id).into]
        given = [one for items, count in came for one in (*items, *itertools.repeat(links.UNTOLD, count - len(items)))]
        if len(came) > 1:
            given = run.loops.in_turn(given, run.loops.turns(step.node_id), made.__getitem__) or []
        if len(given) != step.input_count:  # pinned since, too: their numbers say nothing
            given = [links.UNTOLD] * step.input_count
        if step.node_id in run.pins:
            made[step.node_id] = links.again(run.pins[step.node_id], given, None)
        else:
            made_of = {} if step.made_of is None and len(given) > 1 else step.made_of  # their count says nothing: IF and Sort give them otherwise
            made[step.node_id] = links.again(step.outputs, given, made_of)
            if given and step.made_of is None:
                _untold(made[step.node_id])
    for node_id in run.pins.keys() - made.keys():  # not run yet: of what a run will know
        made[node_id] = links.again(run.pins[node_id], [], None)
        _untold(made[node_id])
    return made.__getitem__


def _untold(outputs: links.Outputs) -> None:
    for one in itertools.chain.from_iterable(outputs.values()):
        if one.of is None:
            one.of = links.UNTOLD


def _as_kept(run: Read) -> Gave:
    """The same as the run's records have it."""
    records = {step.node_id: step.outputs or {} for step in run.steps}
    return lambda node_id: run.pins[node_id] if node_id in run.pins else records[node_id]


def _outputs(run: Read, gave: Gave, before: int) -> Iterator[tuple[str, list[Any]]]:
    """(step's id, the items an expression reads under its name) of the steps of the workflow now that ran before the position `before`, and
    of its pinned ones: a pin overrides what the step gave."""
    for step in run.steps:
        if step.position < before and step.outputs is not None and step.node_id in run.now.names and step.node_id not in run.pins:
            yield step.node_id, item_tools.by_name(step.node_type, gave(step.node_id), step.status == "skipped")
    kinds = {step.node_id: step.node_type for step in run.steps}
    for node_id in run.pins:
        if node_id in run.now.names:
            yield node_id, item_tools.by_name(kinds.get(node_id), gave(node_id), False)


def _before(run: Read, gave: Gave, place: Place) -> list[Any] | None:
    """The items the steps before it give the step; None when none of them gave anything there."""
    there = {*run.pins, *(step.node_id for step in run.steps if step.status in ("success", "skipped") and step.outputs is not None)}
    found = [gave(one).get(output, []) for one, output in run.now.into if one in there]
    if not found:
        return None
    items = [item for some in found for item in some]
    if len(found) < 2 or not run.linked:
        return items
    in_turn = run.loops.in_turn(items, place.turns, gave)
    return items if in_turn is None and run.this is None else in_turn


@dataclasses.dataclass(frozen=True)
class _Others:
    """What the other steps gave, by their names: all the records have of it (`data`), and by the batches of the loop the step stands in
    (`in_batch`). `partly`: of which a run has another part there than the records say; `cut`: which gave more than is kept."""

    data: dict[str, list[Any]] = dataclasses.field(default_factory=dict)
    in_batch: dict[str, dict[int, list[Any]]] = dataclasses.field(default_factory=dict)
    partly: set[str] = dataclasses.field(default_factory=set)
    cut: set[str] = dataclasses.field(default_factory=set)

    def read_in(self, batch: int | None) -> dict[str, list[Any]]:
        if batch is None:
            return self.data
        return {name: self.in_batch[name].get(batch, []) if name in self.in_batch else found for name, found in self.data.items()}


def _others(run: Read, gave: Gave, place: Place, is_placed: bool) -> _Others:
    """`is_placed`: whether the batch of each of the step's own items is known."""
    found, position = _Others(), run.this.position if run.this else len(run.steps)
    for one, items in _outputs(run, gave, position):
        name = run.now.names[one]
        if one in place.around:
            items = gave(one).get(loops.BATCH, items)  # the loop itself: its batch, not what is done
        found.data[name] = item_tools.data_of(items)
        theirs = run.loops.of_each(items, place.turns, gave) if one in place.inside and one not in run.pins else [None] * len(items)
        if known := grouped(found.data[name], theirs):
            found.in_batch[name] = known
        # of a loop in the loop a run has the last batch there
        if one in place.joined and (not is_placed or None in theirs or one in place.behind or one in run.pins):
            found.partly.add(name)
        if any(count > len(gave(one).get(output, [])) for output, count in run.counts.get(one, {}).items()):
            found.cut.add(name)
    # of a step further on in the loop a run has there what it gave in the batch before
    found.partly.update(run.now.names[step.node_id] for step in run.steps if step.position >= position and step.node_id in place.joined and step.node_id in run.now.names)
    return found


def _itself(run: Read, given: Sequence[Any], before: Sequence[Any] | None) -> list[Any]:
    """The items as the steps before gave them, knowing what they were made of."""
    found = [came if dict(came) == one else None for one, came in zip(given, before or (), strict=False)]
    unknown = links.UNTOLD if run.now.into else None
    return [came or links.Linked(one, of=unknown) for one, came in itertools.zip_longest(given, found[:len(given)])]


def _came(run: Read) -> int:
    """How many items the steps before one that did not run gave it."""
    there = {*run.pins, *(step.node_id for step in run.steps if step.status in ("success", "skipped"))}
    return sum(run.counts[one].get(output, 0) for one, output in run.now.into if one in there)


def of_step(run: Read, alone: bool = False) -> counting.Input | None:
    """The step's input, and what an expression reads for each of its items; None when nothing gave it one, unless (`alone`) the expressions
    ask nothing of it."""
    gave = linked(run) if run.linked else _as_kept(run)
    place = run.loops.place(run.node_id, run.now.into)
    before = _before(run, gave, place) if run.this is None or run.linked else None
    given = before if run.this is None else run.got
    if given is None or (alone and not given):
        if not alone or not run.asks.nothing:
            return None
        given = []
    total = max(len(given), run.this.input_count if run.this else _came(run))
    itself = _itself(run, given, before) if run.linked else given
    of_mine = run.loops.of_each(itself, place.turns, gave) if run.linked else [None] * len(given)  # None: all at once, or nobody can tell
    is_placed = place.turns.at_once or (place.turns.is_told and None not in of_mine)
    others = _others(run, gave, place, is_placed) if run.asks.steps or run.asks.origin else _Others()
    behind, leading = ({run.now.names[one] for one in some if one in run.now.names} for some in (place.behind, place.leading))
    stale, unsure = behind | others.cut, behind | (others.partly - leading)  # of those it was made of the links tell

    def tells(*values: Any) -> bool:
        asked, hidden = reads(list(values)), others.partly | others.cut
        if (not is_placed and {"index", "items"} & set(asked.words)) or ("items" in asked.words and len(given) < total):
            return False
        return not hidden or set(asked.steps) <= others.data.keys() - hidden

    data = item_tools.data_of(given)
    mine = grouped(range(len(given)), of_mine)  # the places of the items of a batch
    index_of = {at: number for places in mine.values() for number, at in enumerate(places)}

    @functools.lru_cache(maxsize=1)
    def read_in(batch: int | None) -> tuple[list[Any], dict[str, list[Any]], dict[str, Any]]:
        """What the items of a batch read alike: the batch, what the other steps gave, and the places of that (links.Origins)."""
        return data if batch is None else [data[at] for at in mine[batch]], others.read_in(batch), {}

    def context(index: int) -> dict[str, Any]:
        one = given[index] if given else {"json": {}}
        items, by_names, places = read_in(of_mine[index] if given else None)
        return {"json": one.get("json", {}), "binary": item_tools.files_of(one), "index": index_of.get(index, index), "items": items, "steps": by_names,
                "origin": links.Origins(itself[index] if itself else one, by_names, stale, places, unsure), **run.alike}

    return counting.Input(given, total, context, tells)
