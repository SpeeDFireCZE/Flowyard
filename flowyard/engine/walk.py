# SPDX-License-Identifier: AGPL-3.0-or-later
"""Walking a workflow (design of runs, B2; design 0.1, 6.4 and M14).

- Only the steps reachable from the step the run starts with take part. A step is ready when every
  reachable step before it has finished; the ready steps go by depth from the start, then y, then x.
- A step's input is the items of all connections into it, in the order of the connections; a
  turned-off connection ("disabled": true) carries nothing. A step that gets nothing is skipped and
  passes nothing on; a turned-off step (settings.disabled) passes its input to every output of its own (the owner,
  4. 12.: IF's true and false, each branch of Switch); a turned-off Loop in batches to Done only.
- Steps work item by item (run_item) or on the whole input (run_batch). For an item that fails,
  settings.retry {max, wait_seconds} tries it again; then settings.on_error decides: stop (the
  default: the run ends with an error), continue (the item goes on as it came) or error_output
  (it goes to the output "error" with the sentence).
- A step's output may hold at most MAX_ITEMS items and about MAX_BYTES of JSON. The deadline and
  cancelling are looked at before each step and each item.
- on_step gets the record of every step as it finished: its input and outputs that fit store_bytes, exact counts.

The walk never raises for what a step or a definition does: it answers an Outcome."""
# Adapted from Flowyard's prototype (same author): reachability, Kahn's order and
# the record of each step; items, retries, on_error and the limits are new.
from __future__ import annotations

import dataclasses
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from .. import masking, nodes, step_versions
from ..i18n_keys import N_
from ..nodes.base import ERROR, StepContext, end_kept, take_log
from . import StepFailed, WaitForAnswer, is_off, settings_of
from . import items as item_tools
from . import links, loops, packages, pause
from .kept import Kept, join

MAX_ITEMS = 100_000
MAX_BYTES = 64 * 2**20
TOO_MUCH_DATA = N_("Too much data: a step may give at most 100 000 items and about 64 MB.")
TOO_LONG = N_("The run took longer than {minutes} minutes.")
UNKNOWN_STEP = N_("This step is unknown.")
NO_START = N_("The step to start with is no trigger of this workflow.")
LOOP = N_("The connections go round in a circle.")
UNEXPECTED = N_("The step broke unexpectedly: {detail}")
STOPPED_HERE = N_("The run was stopped here.")
STOPPED_IN_BATCH = N_("The run stopped in batch {batch} of this loop.")
NOT_REACHED = N_("The start does not reach this step.")


@dataclasses.dataclass
class RunContext:
    execution_id: int
    workflow_id: int
    workflow_name: str
    environment: str
    started_at: datetime
    deadline: float  # time.monotonic() by which the run must end
    max_minutes: int  # for the sentence of a run that took too long
    cancelled: Callable[[], bool]
    store_bytes: int  # how much of a step's input or output its record keeps
    allowed_hosts: list[str]  # internal hosts HTTP Request may call (Settings → Runs)
    save_file: Callable[..., Any]  # (stream, name, mime) -> FileRef, within the run's caps
    open_file: Callable[..., Any]  # (FileRef) -> a readable binary stream
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    respond: Callable[[dict[str, Any]], None] | None = None  # a webhook call's answer (plan 18); None: none waits
    form_run: bool = False  # a form started it (plan 29): Form ending answers its sender, Respond to webhook none
    # Run a workflow (plan 20): (workflow id, items, wait) -> what its run's last step gave ([] without waiting);
    # StepFailed when it may not be called or its run failed. None: no run on the server.
    call_workflow: Callable[[int, list[Any], bool], list[Any]] | None = None
    # A credential's values (plan 21): (credential id) -> credentials.runtime.Values; StepFailed when the run may not.
    credential: Callable[[Any], Any] | None = None
    request_approval: Callable[[dict[str, Any]], str] | None = None  # Approval (plan 35): a new request's link
    called_waiting: bool = False  # a call with Wait for it (plan 35)
    debug: bool = False  # a run of step-by-step debugging (plans 26, 35)
    package_out: list[Any] | None = None  # a package's call (plan 38): what reaches its Package output
    variables: Callable[[str, Any], Any] | None = None  # ("read", [names]) / ("write", {name, value, type}) (plan 36)
    hide: Callable[[Any], Any] = lambda value: value  # without the secrets of the credentials the run used
    shared: dict[str, Any] = dataclasses.field(default_factory=dict)  # vars read once, the steps' lines (39), what reads pages

    @property
    def at(self) -> tuple[str, str, float] | None:
        """The step it is at, its name, and since when (time.monotonic()); in `shared`, as a package walks with a copy of this."""
        return self.shared.get("at")


def unexpected(error: Exception) -> str:
    """What a step's own error says; cut shorter still where it is kept."""
    return masking.cut("".join(traceback.format_exception_only(type(error), error)).strip(), 5000)


@dataclasses.dataclass
class StepRecord:
    position: int
    node_id: str
    node_name: str
    node_type: str
    status: str  # success | error | skipped
    started_at: datetime
    finished_at: datetime
    duration_ms: int
    input: list[Any]
    input_count: int
    input_shown: int
    outputs: dict[str, list[Any]]
    output_counts: dict[str, int]
    outputs_shown: dict[str, int]
    error: dict[str, Any] | None  # {message, values, item, attempt}
    reused: bool = False  # its data were taken from the last run, it did not run (plan 19)
    times: int = 1  # the batches of a loop it ran, joined in this one record (plan 20)
    log: list[str] | None = None  # the lines Code wrote with console (plan 39)
    made_of: dict[str, Any] | None = None  # which items of its input its own were made of (links.numbers)


@dataclasses.dataclass
class Outcome:
    status: str  # success | error | canceled | waiting (plan 35)
    error_message: str | None = None
    error_values: dict[str, Any] | None = None
    error_node_id: str | None = None
    last_items: list[Any] = dataclasses.field(default_factory=list)  # what came to the last end of the flow
    paused: dict[str, Any] | None = None  # waiting: the snapshot to resume from (engine/pause.py)


class _Stop(Exception):
    """The run ends here (cancelled or out of time)."""

    def __init__(self, outcome: Outcome) -> None:
        self.outcome = outcome


def members_of(definition: dict[str, Any], start: str, stop_at: str | frozenset[str] | None,
               stop_before: bool = False) -> set[str] | None:
    """The steps a run from `start` walks: all, or for a run to `stop_at` (plan 19; or to a package's calls: through)
    those on a way to it and it, None when not reached; after a loop its whole body (its Done), in a body only the way
    to it (plan 20). `stop_before`: up to `stop_at` without it (plan 26: what goes into it, before it runs)."""
    if stop_at is None:
        return loops.reached([start], definition.get("edges", []))
    # a connection turned off leads nowhere (audit of 24. 12.: a step sent its mail on the way to a step that got nothing)
    members = loops.reached([start], [edge for edge in definition.get("edges", []) if not edge.get("disabled")])
    if isinstance(stop_at, frozenset):  # the calls of a package, for a run to its step (packages.through)
        return set().union(*(members_of(definition, start, one) or set() for one in stop_at))
    if stop_at not in members:
        return None
    if stop_before:  # a loop's body goes with it: it only runs through the loop (review of plan 26, I2)
        found = members_of(definition, start, stop_at) or set()  # never None: the start reaches it
        return found - {stop_at} - loops.body(stop_at, loops.forward(definition))
    every = loops.forward(definition)
    members &= loops.reached([stop_at], [edge for edge in every if edge["from"] in members and edge["to"] in members
                                         and not edge.get("disabled")], back=True)
    while True:
        more: set[str] = set()
        for loop_id in loops.loop_ids(definition) & members:
            inside = loops.body(loop_id, every)
            if stop_at not in inside:
                more |= inside - members
        if not more:
            return members
        members |= more


def _order(definition: dict[str, Any], members: set[str], start: str) -> list[str] | None:
    """Kahn's order over `members`, ready steps by depth from the start, then y, then x, the ways back
    into loops left out (plan 20); None for a circle."""
    edges = [edge for edge in loops.forward(definition) if edge["from"] in members and edge["to"] in members]
    place = {node["id"]: (node.get("position") or [0, 0]) for node in definition["nodes"]}
    index = {node["id"]: number for number, node in enumerate(definition["nodes"])}
    depth = dict.fromkeys(members, 0)
    waiting = dict.fromkeys(members, 0)
    for edge in edges:
        waiting[edge["to"]] += 1
    ready, order = [start] if waiting[start] == 0 else [], []
    while ready:
        ready.sort(key=lambda node_id: (depth[node_id], place[node_id][1], place[node_id][0], index[node_id]))
        current = ready.pop(0)
        order.append(current)
        for edge in edges:
            if edge["from"] == current:
                depth[edge["to"]] = max(depth[edge["to"]], depth[current] + 1)
                waiting[edge["to"]] -= 1
                if waiting[edge["to"]] == 0:
                    ready.append(edge["to"])
    return order if len(order) == len(members) else None


def _attempts(settings: dict[str, Any]) -> tuple[int, float]:
    retry = settings.get("retry") if isinstance(settings.get("retry"), dict) else {}
    tries = retry.get("max", 0)
    wait = retry.get("wait_seconds", 1)
    tries = tries if isinstance(tries, int) and not isinstance(tries, bool) else 0
    wait = wait if isinstance(wait, (int, float)) and not isinstance(wait, bool) else 1
    return 1 + min(5, max(0, tries)), min(60.0, max(1.0, float(wait)))


class _Walk:
    def __init__(self, definition: dict[str, Any], context: RunContext, on_step: Callable[[StepRecord], None],
                 reuse: dict[str, dict[str, Any]] | None = None, resume: dict[str, Any] | None = None):
        self.definition, self.context, self.on_step = step_versions.upgrade(definition), context, on_step  # plan 66
        self.nodes: dict[str, dict[str, Any]] = {node["id"]: node for node in self.definition.get("nodes", [])}
        self.edges: list[dict[str, Any]] = self.definition.get("edges", [])
        self.forward = loops.forward(self.definition)
        self.members: set[str] = set()  # the steps it walks
        self.produced: dict[str, dict[str, list[Any]]] = {}  # {step: {output: its items}}
        self.reuse = reuse or {}  # node id -> {input, outputs}: data taken from the last run (plan 19)
        self.position = 0
        self.by_name: dict[str, list[dict[str, Any]]] = {}
        # The records of the steps of the loops being walked, innermost last: {node id: entry} (plan 20)
        self.collectors: list[tuple[set[str], dict[str, dict[str, Any]]]] = []
        self.taken_on: set[tuple[str, str]] = set()  # (step, output) a connection leads on from, in the walk
        self.last: list[Any] = []  # what came to the last end of the flow that got anything
        self.skipped: set[str] = set()  # the steps that gave on what came, or got nothing
        self.package_records: dict[str, dict[str, dict[str, Any]]] = {}  # {package: its steps' entries} (packages.call)
        self.cut: packages.Cut | None = None  # a run to a step of a package
        self.stale: set[str] = set()  # the names of a loop's steps whose data are of another batch (links.Origins)
        self.done: set[str] = set()  # resumed (plan 35): the steps that finished before the pause
        self.waking = resume  # resumed: {"paused": snapshot, "wake": why}

    # -- the clock and cancelling --------------------------------------------------------------
    def check(self, node_id: str | None) -> None:
        if node_id and (self.context.at is None or self.context.at[0] != node_id):
            self.context.shared["at"] = node_id, self.nodes[node_id]["name"], time.monotonic()
        if self.context.cancelled():
            raise _Stop(Outcome("canceled"))
        if time.monotonic() > self.context.deadline:
            raise _Stop(Outcome("error", TOO_LONG, {"minutes": self.context.max_minutes}, node_id))

    # -- the record ----------------------------------------------------------------------------
    def record(self, node: dict[str, Any], status: str, started: datetime, clock: float, given: list[Any],
               outputs: dict[str, list[Any]], error: dict[str, Any] | None, reused: bool = False,
               times: int = 1, made_of: dict[str, Any] | None = None) -> None:
        store = self.context.store_bytes
        kept = {name: Kept(store).add(made) for name, made in outputs.items()}
        if not reused:
            made_of = links.numbers({name: made[:len(kept[name].items)] for name, made in outputs.items()}, given)
        entry = {"node": node, "status": status, "started": started, "finished": self.context.clock(), "made_of": made_of,
                 "duration": int((time.monotonic() - clock) * 1000), "error": error, "reused": reused, "times": times,
                 "input": Kept(store).add(given), "outputs": kept}
        self.emit(entry)

    def gave(self, node: dict[str, Any], outputs: dict[str, list[Any]], skipped: bool = False) -> None:
        """What a step gave: to the steps after it, by its name (steps["..."]) and, what no connection takes on, as the
        run's last items."""
        node_id, kind = node["id"], node.get("type")
        self.produced[node_id] = outputs
        self.by_name[node["name"]] = item_tools.data_of(item_tools.by_name(kind, outputs, skipped))
        self.stale.discard(node["name"])
        if skipped:
            self.skipped.add(node_id)
        else:
            self.skipped.discard(node_id)  # nothing came to it in an earlier batch
        ends = {name: items for name, items in outputs.items() if (node_id, name) not in self.taken_on}
        self.last = item_tools.by_name(kind, ends, skipped) or self.last

    def emit(self, entry: dict[str, Any]) -> None:
        """A step's record to the run, or, for a step of a loop being walked, joined with its other batches."""
        if self.collectors and entry["node"]["id"] in self.collectors[-1][0]:
            gathered = self.collectors[-1][1]
            if entry["node"]["id"] in gathered:
                join(gathered[entry["node"]["id"]], entry)
            else:
                gathered[entry["node"]["id"]] = entry
            return
        node, kept = entry["node"], entry["input"]
        self.on_step(StepRecord(
            position=self.position, node_id=node["id"], node_name=node["name"], node_type=node["type"],
            status=entry["status"], started_at=entry["started"], finished_at=entry["finished"],
            duration_ms=entry["duration"], input=kept.items, input_count=kept.count, input_shown=len(kept.items),
            outputs={name: one.items for name, one in entry["outputs"].items()},
            output_counts={name: one.count for name, one in entry["outputs"].items()},
            outputs_shown={name: len(one.items) for name, one in entry["outputs"].items()},
            error=entry["error"], reused=entry["reused"], times=entry["times"], made_of=links.shortened(entry["made_of"]),
            log=take_log(self.context, node["id"])))
        self.position += 1

    # -- one step ------------------------------------------------------------------------------
    def run_step(self, node: dict[str, Any], step: type[nodes.NodeType], given: list[Any],
                 inputs: dict[str, list[Any]]) -> tuple[dict[str, list[Any]], dict[str, Any] | None]:
        """The outputs of a step that ran and the error of its first failed item, if it went on;
        StepFailed (with .item and .attempt) for one that stops the run."""
        context = StepContext(node=node, step=step, items=given, run=self.context, steps=self.by_name, inputs=inputs,
                              stale=self.stale, pause=lambda seconds: self.wait(seconds, node["id"]),
                              package=lambda chosen, given: packages.call(self, chosen, given, node["id"]))  # plan 38
        pause.wake(self.waking, node["id"], context)
        try:
            return self.step_outputs(context)
        except WaitForAnswer as waiting:
            waiting.kept = context.kept
            raise
        finally:
            context.close()

    def step_outputs(self, context: StepContext) -> tuple[dict[str, list[Any]], dict[str, Any] | None]:
        node, step, settings = context.node, context.step, settings_of(context.node)
        outputs: dict[str, list[Any]] = {name: [] for name in step.outputs_with(node)}
        if not step.by_item(node):
            self.check(node["id"])
            _add(outputs, step.outputs, self.attempt(lambda: step.run_batch(context), settings, None, node["id"], _Tally(),
                                                     links.Sources(context.items).of))
            return links.told(outputs, context.items), None
        on_error = settings.get("on_error")
        first_error = None
        made = _Tally()
        for index, one in enumerate(context.items):
            self.check(node["id"])
            try:
                produced = self.attempt(lambda one=one, index=index: step.run_item(context, index, one), settings, index,
                                        node["id"], made, lambda _made, one=one: one)
            except StepFailed as failed:
                if on_error not in ("continue", "error_output") or failed.message == TOO_MUCH_DATA:
                    raise
                first_error = first_error or _error_of(failed)
                if on_error == "continue":
                    next(iter(outputs.values()), []).append(one)  # its first output (Switch: case 1), if it has one
                    made.add([one])
                else:
                    gone = item_tools.Linked({**one, "json": {**one.get("json", {}), "error": {"message": failed.words()}}}, of=one)
                    outputs[ERROR].append(gone)
                    made.add([gone])
                continue
            _add(outputs, step.outputs, produced)
        return outputs, first_error

    def attempt(self, work: Callable[[], Any], settings: dict[str, Any], index: int | None, node_id: str,
                tally: _Tally, made_of: Callable[[Any], Any]) -> dict[str, list[Any]]:
        """What the work gives, tried as often as the settings say; `tally` counts it as it is made, `made_of` says of which
        item each was made."""
        tries, wait = _attempts(settings)
        before = tally.items, tally.size
        for attempt in range(1, tries + 1):
            try:
                return _checked(work(), tally, made_of)
            except (_Stop, WaitForAnswer):  # Cancel or the deadline in a step's own wait (Wait), or a pause
                raise
            except StepFailed as failed:
                problem = failed
                if failed.message == TOO_MUCH_DATA:  # again it would be no less
                    raise
            except Exception as error:  # noqa: BLE001 - a bug in a step is the step's error, never the run's end
                problem = StepFailed(UNEXPECTED, detail=unexpected(error))
            problem.values = self.context.hide(problem.values)  # before a sentence is made of them, and goes on as data
            tally.items, tally.size = before  # what it gave before it failed goes nowhere
            if attempt < tries:
                self.wait(wait, node_id)
                continue
            problem.item, problem.attempt = index, attempt
            raise problem
        raise AssertionError("unreachable")

    def wait(self, seconds: float, node_id: str) -> None:
        """The wait before a retry, a second at a time: Cancel and the deadline cut it (review M1)."""
        while seconds > 0:
            self.check(node_id)
            piece = min(1.0, seconds)
            self.context.sleep(piece)
            seconds -= piece
        self.check(node_id)

    # -- the whole run -------------------------------------------------------------------------
    def run(self, start_node_id: str, first_items: list[Any], stop_at: str | None = None,
            stop_before: bool = False) -> Outcome:
        start = self.nodes.get(start_node_id)
        start_type = nodes.REGISTRY.get(start["type"]) if start else None
        if start is None or start_type is None or not start_type.is_trigger():
            return Outcome("error", NO_START)
        members = members_of(self.definition, start_node_id, stop_at, stop_before)
        if members is None:
            return Outcome("error", NOT_REACHED, None, stop_at)
        self.members = members
        self.taken_on = {(edge["from"], edge["output"]) for edge in self.edges if edge["to"] in members and not edge.get("disabled")}
        order = _order(self.definition, members, start_node_id)
        if order is None:
            return Outcome("error", LOOP)
        self.done = pause.restore(self, self.waking, order)
        try:
            outcome = self.walk(order, start_node_id, first_items)
        except _Stop as stop:
            outcome = stop.outcome
        finally:
            end_kept(self.context.shared)
        packages.flush(self)  # the records of the packages' steps, joined across their calls (plan 38)
        return outcome or Outcome("success", last_items=self.last)

    def walk(self, sequence: list[str], start_id: str | None = None, first_items: list[Any] | None = None) -> Outcome | None:
        """The steps of `sequence` in order: a loop walks its body itself (plan 20); an Outcome when the run
        ends early."""
        walked: set[str] = set()
        for node_id in sequence:
            node = self.nodes[node_id]
            if node_id in walked or pause.passed(self, node, walked):
                continue
            self.check(node_id if self.position else None)
            loop = node.get("type") == loops.LOOP
            inside = loops.body(node_id, self.forward) & self.members if loop else set()
            walked |= inside
            if loop and node_id not in self.reuse:  # a pinned one gives its data, its batch does not run
                outcome = self.loop(node, [one for one in sequence if one in inside], inside)
            else:
                outcome = self.one(node, node_id == start_id, first_items or [])
            if outcome is not None:
                return outcome
        return None

    def came(self, edge: dict[str, Any]) -> list[Any]:
        """The items a connection brings now: none from a step this walk does not walk, or one turned off."""
        if edge["from"] not in self.members or edge.get("disabled"):
            return []
        return self.produced.get(edge["from"], {}).get(edge["output"], [])

    def given(self, node: dict[str, Any]) -> dict[str, list[Any]]:
        """The items that come to a step by input (plan 18: Merge's a and b), in the order of the step's inputs."""
        step = nodes.REGISTRY.get(node["type"])
        by_input: dict[str, list[Any]] = {name: [] for name in (step.inputs if step else ())}
        for edge in self.edges:
            if edge["to"] == node["id"]:
                by_input.setdefault(edge["input"], []).extend(self.came(edge))
        return by_input

    def loop(self, node: dict[str, Any], inside_order: list[str], inside: set[str]) -> Outcome | None:
        """Loop in batches (plan 20): the body runs once for each batch; what comes back into Back is gathered
        and Done gives it (with no way back, the items as they came). The loop's record, then its body's,
        each body step once with its batches joined."""
        started, clock, loop_id = self.context.clock(), time.monotonic(), node["id"]
        given = self.given(node)["main"]
        if not given or is_off(node):  # nothing to loop over, or turned off: the items go to Done
            outputs = {loops.BATCH: [], loops.DONE: list(given)}
            self.gave(node, outputs, skipped=True)
            self.record(node, "skipped", started, clock, given, outputs, None, times=0)
            return None
        step = nodes.REGISTRY[loops.LOOP]
        context = StepContext(node=node, step=step, items=given, run=self.context, steps=self.by_name,
                              inputs={"main": given, "back": []}, stale=self.stale, pause=lambda seconds: self.wait(seconds, loop_id))
        try:
            size = context.param("batch_size")
        except StepFailed as failed:
            return self.failed(node, started, clock, given, step.outputs, failed)
        if isinstance(context.raw("batch_size"), str):
            context.say(loops.SIZE_SAID, size=size)
        ways_back = [edge for edge in self.edges if edge["to"] == loop_id and edge["input"] == loops.BACK
                     and edge["from"] in self.members and not edge.get("disabled")]
        names = {self.nodes[one]["name"] for one in inside}
        gathered: list[Any] = []
        tally, batches, ended = _Tally(), 0, None
        self.collectors.append((inside, {}))
        try:
            for first in range(0, len(given), size):
                self.check(loop_id)
                batch = given[first:first + size]
                batches += 1
                for one in inside:
                    self.produced.pop(one, None)
                self.stale |= names
                self.produced[loop_id] = {loops.BATCH: batch, loops.DONE: []}
                self.by_name[node["name"]] = item_tools.data_of(batch)  # what its batch reads
                ended = self.walk(inside_order)
                if ended is not None:
                    break
                for edge in ways_back:
                    back = self.came(edge)
                    tally.add(back)
                    gathered += links.cut(back, batch)
        except _Stop:
            self.close_loop(node, started, clock, given, batches, StepFailed(STOPPED_IN_BATCH, batch=batches))
            raise
        except StepFailed as failed:  # what came back is more than a run may hold
            self.close_loop(node, started, clock, given, batches, failed)
            return Outcome("error", failed.message, failed.values or None, loop_id)
        if ended is not None:
            self.close_loop(node, started, clock, given, batches, StepFailed(STOPPED_IN_BATCH, batch=batches))
            return ended
        outputs = {loops.BATCH: given, loops.DONE: gathered if ways_back else list(given)}
        self.stale |= names
        self.gave(node, outputs)
        self.close_loop(node, started, clock, given, batches, None, outputs)
        return None

    def close_loop(self, node: dict[str, Any], started: datetime, clock: float, given: list[Any], batches: int,
                   failed: StepFailed | None, outputs: dict[str, list[Any]] | None = None) -> None:
        """The loop's record (an error, and no outputs, where the run ended in it), then its body's records."""
        _inside, gathered = self.collectors.pop()
        self.record(node, "error" if failed else "success", started, clock, given,
                    outputs or {loops.BATCH: [], loops.DONE: []}, _error_of(failed) if failed else None, times=batches)
        for entry in gathered.values():
            self.emit(entry)

    def one(self, node: dict[str, Any], is_start: bool, first_items: list[Any]) -> Outcome | None:
        started, clock = self.context.clock(), time.monotonic()
        step = nodes.REGISTRY.get(node["type"])
        outputs_of = step.outputs_with(node) if step else ("main",)
        by_input = self.given(node)
        given = [one for items in by_input.values() for one in items]
        taken = self.reuse.get(node["id"])
        if taken is not None:  # its data from the last run: it does not run again (plan 19)
            kept = {name: (taken.get("outputs") or {}).get(name, []) for name in outputs_of}
            outputs, skipped = links.again(kept, given, taken.get("made_of")), taken.get("status") == "skipped"
            self.gave(node, outputs, skipped)
            self.record(node, "skipped" if skipped else "success", started, clock, list(taken.get("input") or []),
                        outputs, taken.get("error"), True, taken.get("times", 1), taken.get("made_of"))
            if self.collectors:  # in a loop's batches its data are given once (and once in each call of a package)
                self.reuse[node["id"]] = {**taken, "outputs": {}, "status": "skipped"}
            return None
        if step is None:
            return self.failed(node, started, clock, [], outputs_of, StepFailed(UNKNOWN_STEP))
        if node.get("type") == packages.INPUT:  # it shows what its Run package gave it (the owner, 11. 12.)
            given = list(first_items)
        skipped = not is_start and (not given or is_off(node))
        first_error = None
        try:
            if is_start:
                outputs = _checked({outputs_of[0]: first_items}, _Tally(), links.Sources(given).of)  # a package's come from its call
            elif skipped:
                # each output of its own (the owner, 4. 12.: always to every output) but Error, within the same limits
                # (review M9); a step with no output (Stop and error) passes nothing on
                outputs = {name: list(given) if name != ERROR else [] for name in outputs_of}
                _Tally().add(given)
            else:
                outputs, first_error = self.run_step(node, step, given, by_input)
        except StepFailed as failed:
            return self.failed(node, started, clock, given, outputs_of, failed)
        except WaitForAnswer as waiting:
            return self.paused(node, started, clock, given, outputs_of, waiting)
        except _Stop as stop:  # cut between its items: the step is in the record, as where it stopped
            said = stop.outcome
            self.record(node, "error", started, clock, given, {name: [] for name in outputs_of},
                        _error_of(StepFailed(said.error_message or STOPPED_HERE, **(said.error_values or {}))))
            raise
        self.gave(node, outputs, skipped)
        self.record(node, "skipped" if skipped else "success", started, clock, given, outputs, first_error)
        return None

    def paused(self, node: dict[str, Any], started: datetime, clock: float, given: list[Any],
               outputs_of: tuple[str, ...], waiting: WaitForAnswer) -> Outcome:
        """The run waits at this step (plan 35): no record yet, the snapshot to resume from."""
        made = pause.snapshot(self, node["id"], waiting.kept)
        problem = pause.problem(self, made)
        if problem:
            return self.failed(node, started, clock, given, outputs_of, StepFailed(problem))
        return Outcome("waiting", paused=made)

    def failed(self, node: dict[str, Any], started: datetime, clock: float, given: list[Any],
               outputs_of: tuple[str, ...], failed: StepFailed) -> Outcome:
        error = _error_of(failed)
        self.record(node, "error", started, clock, given, {name: [] for name in outputs_of}, error)
        if self.context.cancelled():  # it failed because the run was stopped (a called run, plan 20)
            return Outcome("canceled")
        if time.monotonic() > self.context.deadline:  # or because its time ran out (review of plan 20, M6)
            return Outcome("error", TOO_LONG, {"minutes": self.context.max_minutes}, node["id"])
        return Outcome("error", failed.message, failed.values or None, node["id"])


class _Tally:
    """The items and bytes a step has given so far: TOO_MUCH_DATA as soon as either passes its limit, not after the
    whole output is made (review of plan 12, I2), nor all that one item gives: 300 KB from a stranger, a list beside many
    fields, became 100 000 items of 10 000 fields each (audit of 24. 12. 2026)."""

    def __init__(self) -> None:
        self.items = 0
        self.size = 0

    def add(self, items: list[Any]) -> None:
        self.items += len(items)
        if self.items > MAX_ITEMS:
            raise StepFailed(TOO_MUCH_DATA)
        for one in items:
            self.size += item_tools.size_of(one)
            if self.size > MAX_BYTES:
                raise StepFailed(TOO_MUCH_DATA)


def _error_of(failed: StepFailed) -> dict[str, Any]:
    return {"message": failed.message, "values": failed.values, "item": failed.item, "attempt": failed.attempt}


def _checked(answer: Any, tally: _Tally, made_of: Callable[[Any], Any]) -> dict[str, list[Any]]:
    """What a step answered, {output: [items]} or the items of its first, each copied and counted before the next one is
    asked for: a step that makes much of little gives them one at a time."""
    found: dict[str, list[Any]] = {}
    for name, produced in ({"": answer} if isinstance(answer, list) else answer or {}).items():
        items = found[str(name)] = []
        for one in produced or ():
            made = item_tools.checked(one)
            made.of = made_of(one)
            items.append(made)
            tally.add([made])
    return found


def _add(outputs: dict[str, list[Any]], names: tuple[str, ...], produced: dict[str, list[Any]]) -> None:
    for name, items in produced.items():
        outputs.setdefault(name or names[0], []).extend(items)


def run(definition: dict[str, Any], *, start_node_id: str, first_items: list[Any], context: RunContext,
        on_step: Callable[[StepRecord], None], stop_at: str | None = None,
        reuse: dict[str, dict[str, Any]] | None = None, stop_before: bool = False,
        resume: dict[str, Any] | None = None) -> Outcome:
    """From `start_node_id` (giving `first_items`) to `stop_at` (packages.through), `reuse`, `resume` (plans 19, 35)."""
    walker = _Walk(definition, context, on_step, reuse, resume)
    stop_at, stop_before, walker.cut = packages.through(walker.definition, start_node_id, stop_at, stop_before)
    return walker.run(start_node_id, first_items, stop_at, stop_before)
