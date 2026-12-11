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
# Adapted from the prototype (spike/flowyard_spike/engine/executor.py, same author): reachability, Kahn's order and
# the record of each step; items, retries, on_error and the limits are new.
from __future__ import annotations

import dataclasses
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from .. import nodes, step_versions
from ..i18n_keys import N_
from ..nodes.base import StepContext, take_log
from . import StepFailed, WaitForAnswer
from . import items as item_tools
from . import loops, packages, pause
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
BAD_BATCH = N_("A batch has 1 to 10 000 items.")
NOT_REACHED = N_("The start does not reach this step.")
ON_ERROR = ("stop", "continue", "error_output")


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
    shared: dict[str, Any] = dataclasses.field(default_factory=dict)  # the run's: vars read once, Code's lines (39)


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


@dataclasses.dataclass
class Outcome:
    status: str  # success | error | canceled | waiting (plan 35)
    error_message: str | None = None
    error_values: dict[str, Any] | None = None
    error_node_id: str | None = None
    last_items: list[Any] = dataclasses.field(default_factory=list)  # the outputs of the last step that ran
    paused: dict[str, Any] | None = None  # waiting: the snapshot to resume from (engine/pause.py)


class _Stop(Exception):
    """The run ends here (cancelled or out of time)."""

    def __init__(self, outcome: Outcome) -> None:
        self.outcome = outcome


def _reaching(target: str, edges: list[dict[str, Any]]) -> set[str]:
    """The steps from which a way leads to `target`, and `target` (a run to a step; plan 19)."""
    seen, frontier = {target}, [target]
    while frontier:
        current = frontier.pop()
        for edge in edges:
            if edge["to"] == current and edge["from"] not in seen:
                seen.add(edge["from"])
                frontier.append(edge["from"])
    return seen


def _reachable(start: str, edges: list[dict[str, Any]]) -> set[str]:
    seen, frontier = {start}, [start]
    while frontier:
        current = frontier.pop()
        for edge in edges:
            if edge["from"] == current and edge["to"] not in seen:
                seen.add(edge["to"])
                frontier.append(edge["to"])
    return seen


def members_of(definition: dict[str, Any], start: str, stop_at: str | frozenset[str] | None,
               stop_before: bool = False) -> set[str] | None:
    """The steps a run from `start` walks: all, or for a run to `stop_at` (plan 19; or to a package's calls: through)
    those on a way to it and it, None when not reached; after a loop its whole body (its Done), in a body only the way
    to it (plan 20). `stop_before`: up to `stop_at` without it (plan 26: what goes into it, before it runs)."""
    edges = definition.get("edges", [])
    members = _reachable(start, edges)
    if stop_at is None:
        return members
    if isinstance(stop_at, frozenset):  # the calls of a package, for a run to its step (packages.through)
        return set().union(*(members_of(definition, start, one) or set() for one in stop_at))
    if stop_at not in members:
        return None
    if stop_before:  # a loop's body goes with it: it only runs through the loop (review of plan 26, I2)
        found = members_of(definition, start, stop_at) or set()  # never None: the start reaches it
        body = loops.body(definition, stop_at, loops.forward(definition)) if stop_at in loops.loop_ids(definition) \
            else set()
        return found - {stop_at} - body
    every = loops.forward(definition)
    forward = [edge for edge in every if edge["from"] in members and edge["to"] in members]
    members &= _reaching(stop_at, forward)
    while True:
        more: set[str] = set()
        for loop_id in loops.loop_ids(definition) & members:
            inside = loops.body(definition, loop_id, every)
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
        self.reuse = reuse or {}  # node id -> {input, outputs}: data taken from the last run (plan 19)
        self.position = 0
        self.by_name: dict[str, list[dict[str, Any]]] = {}
        self.forward = loops.forward(self.definition)
        # The records of the steps of the loops being walked, innermost last: {node id: entry} (plan 20)
        self.collectors: list[tuple[set[str], dict[str, dict[str, Any]]]] = []
        self.last: list[Any] = []
        self.done: set[str] = set()  # resumed (plan 35): the steps that finished before the pause
        self.waking = resume  # resumed: {"paused": snapshot, "wake": why}

    # -- the clock and cancelling --------------------------------------------------------------
    def check(self, node_id: str | None) -> None:
        if self.context.cancelled():
            raise _Stop(Outcome("canceled"))
        if time.monotonic() > self.context.deadline:
            raise _Stop(Outcome("error", TOO_LONG, {"minutes": self.context.max_minutes}, node_id))

    # -- the record ----------------------------------------------------------------------------
    def record(self, node: dict[str, Any], status: str, started: datetime, clock: float, given: list[Any],
               outputs: dict[str, list[Any]], error: dict[str, Any] | None, reused: bool = False,
               times: int = 1) -> None:
        store = self.context.store_bytes
        entry = {"node": node, "status": status, "started": started, "finished": self.context.clock(),
                 "duration": int((time.monotonic() - clock) * 1000), "error": error, "reused": reused, "times": times,
                 "input": Kept(store).add(given), "outputs": {name: Kept(store).add(made) for name, made in outputs.items()}}
        self.emit(entry)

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
            error=entry["error"], reused=entry["reused"], times=entry["times"],
            log=take_log(self.context, node["id"])))
        self.position += 1

    # -- one step ------------------------------------------------------------------------------
    def run_step(self, node: dict[str, Any], step: type[nodes.NodeType], given: list[Any],
                 inputs: dict[str, list[Any]] | None = None) -> tuple[dict[str, list[Any]], dict[str, Any] | None]:
        """The outputs of a step that ran and the error of its first failed item, if it went on;
        StepFailed (with .item and .attempt) for one that stops the run."""
        settings = node.get("settings") if isinstance(node.get("settings"), dict) else {}
        outputs: dict[str, list[Any]] = {name: [] for name in step.outputs_of(node.get("params"))}
        context = StepContext(node=node, step=step, items=given, run=self.context, steps=self.by_name,
                              inputs=inputs or {name: [] for name in step.inputs},
                              pause=lambda seconds: self.wait(seconds, node["id"]),
                              package=lambda chosen, given: packages.call(self, chosen, given, node["id"]))  # plan 38
        pause.wake(self.waking, node["id"], context)
        try:
            return self.step_outputs(node, step, given, context, outputs, settings)
        except WaitForAnswer as waiting:
            waiting.kept = context.kept
            raise

    def step_outputs(self, node: dict[str, Any], step: type[nodes.NodeType], given: list[Any], context: StepContext,
                     outputs: dict[str, list[Any]], settings: dict[str, Any]) -> tuple[dict[str, list[Any]], Any]:
        if not step.by_item(node):
            self.check(node["id"])
            produced = self.attempt(lambda: step.run_batch(context), settings, None, node["id"])
            _Tally().add([one for items in produced.values() for one in items])
            _add(outputs, step.outputs, produced)
            return outputs, None
        on_error = settings.get("on_error") if settings.get("on_error") in ON_ERROR else "stop"
        first_error = None
        made = _Tally()
        for index, one in enumerate(given):
            self.check(node["id"])
            try:
                produced = self.attempt(lambda one=one, index=index: step.run_item(context, index, one), settings, index,
                                        node["id"])
            except StepFailed as failed:
                if on_error == "stop":
                    raise
                first_error = first_error or _error_of(failed)
                if on_error == "continue":
                    next(iter(outputs.values()), []).append(one)  # its first output (Switch: case 1), if it has one
                    made.add([one])
                else:
                    gone = {**one, "json": {**one.get("json", {}), "error": {"message": failed.message,
                                                                              "values": failed.values}}}
                    outputs.setdefault("error", []).append(gone)
                    made.add([gone])
                continue
            made.add([one for items in produced.values() for one in items])
            _add(outputs, step.outputs, produced)
        return outputs, first_error

    def attempt(self, work: Callable[[], Any], settings: dict[str, Any], index: int | None, node_id: str) -> Any:
        tries, wait = _attempts(settings)
        for attempt in range(1, tries + 1):
            try:
                return _checked(work())
            except (_Stop, WaitForAnswer):  # Cancel or the deadline in a step's own wait (Wait), or a pause
                raise
            except StepFailed as failed:
                problem = failed
            except Exception as error:  # noqa: BLE001 - a bug in a step is the step's error, never the run's end
                detail = "".join(traceback.format_exception_only(type(error), error)).strip()
                problem = StepFailed(UNEXPECTED, detail=detail[:500])
            if attempt < tries:
                self.wait(wait, node_id)
                continue
            problem.item, problem.attempt = index, attempt  # type: ignore[attr-defined]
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
        nodes_by_id = {node["id"]: node for node in self.definition.get("nodes", [])}
        start = nodes_by_id.get(start_node_id)
        start_type = nodes.REGISTRY.get(start["type"]) if start else None
        if start is None or start_type is None or not start_type.is_trigger():
            return Outcome("error", NO_START)
        edges = self.definition.get("edges", [])
        members = members_of(self.definition, start_node_id, stop_at, stop_before)
        if members is None:
            return Outcome("error", NOT_REACHED, None, stop_at)
        order = _order(self.definition, members, start_node_id)
        if order is None:
            return Outcome("error", LOOP)
        produced: dict[str, dict[str, list[Any]]] = {}
        self.done = pause.restore(self, self.waking, produced)
        try:
            outcome = self.walk(order, produced, edges, members, nodes_by_id, start_node_id, first_items)
        except _Stop as stop:
            outcome = stop.outcome
        packages.flush(self)  # the records of the packages' steps, joined across their calls (plan 38)
        return outcome or Outcome("success", last_items=self.last)

    def walk(self, sequence: list[str], produced: dict[str, Any], edges: list[dict[str, Any]], members: set[str],
             nodes_by_id: dict[str, dict[str, Any]], start_id: str | None = None,
             first_items: list[Any] | None = None) -> Outcome | None:
        """The steps of `sequence` in order: a loop walks its body itself (plan 20); an Outcome when the run
        ends early."""
        walked: set[str] = set()
        for node_id in sequence:
            if node_id in walked or pause.passed(self, nodes_by_id[node_id], members, walked):
                continue
            self.check(node_id if self.position else None)
            node = nodes_by_id[node_id]
            if node.get("type") == loops.LOOP and node_id != start_id:
                inside = loops.body(self.definition, node_id, self.forward) & members
                outcome = self.loop(node, [one for one in sequence if one in inside], inside, produced, edges, members,
                                    nodes_by_id)
                walked |= inside
                if outcome is not None:
                    return outcome
                if produced[node_id][loops.DONE]:
                    self.last = list(produced[node_id][loops.DONE])
                continue
            outcome = self.one(node, node_id == start_id, first_items or [], produced, edges, members)
            if outcome is not None:
                return outcome
            if node_id in produced and any(produced[node_id].values()):
                self.last = [one for items in produced[node_id].values() for one in items]
        return None

    def loop(self, node: dict[str, Any], inside_order: list[str], inside: set[str], produced: dict[str, Any],
             edges: list[dict[str, Any]], members: set[str], nodes_by_id: dict[str, dict[str, Any]]) -> Outcome | None:
        """Loop in batches (plan 20): the body runs once for each batch; what comes back into Back is gathered
        and Done gives it (with no way back, the items as they came). The loop's record, then its body's,
        each body step once with its batches joined."""
        started, clock, loop_id = self.context.clock(), time.monotonic(), node["id"]
        given = [one for edge in edges if edge["to"] == loop_id and edge["input"] == "main" and edge["from"] in members
                 and not edge.get("disabled") for one in produced.get(edge["from"], {}).get(edge["output"], [])]
        settings = node.get("settings") if isinstance(node.get("settings"), dict) else {}
        if not given or settings.get("disabled"):  # nothing to loop over, or turned off: the items go to Done
            produced[loop_id] = {loops.BATCH: [], loops.DONE: list(given)}
            self.by_name[node["name"]] = item_tools.data_of(given)
            self.record(node, "skipped", started, clock, given, produced[loop_id], None, times=0)
            return None
        step = nodes.REGISTRY[loops.LOOP]
        context = StepContext(node=node, step=step, items=given, run=self.context, steps=self.by_name,
                              inputs={"main": given, "back": []}, pause=lambda seconds: self.wait(seconds, loop_id))
        size = _whole_number(context.param("batch_size", 0))
        if size is None or not 1 <= size <= loops.MAX_BATCH:
            return self.failed(node, started, clock, given, step.outputs, StepFailed(BAD_BATCH))
        ways_back = [edge for edge in edges if edge["to"] == loop_id and edge["input"] == loops.BACK
                     and edge["from"] in members and not edge.get("disabled")]
        gathered: list[Any] = []
        tally, batches, ended = _Tally(), 0, None
        self.collectors.append((inside, {}))
        try:
            for first in range(0, len(given), size):
                self.check(loop_id)
                batches += 1
                for one in inside:
                    produced.pop(one, None)
                produced[loop_id] = {loops.BATCH: given[first:first + size], loops.DONE: []}
                ended = self.walk(inside_order, produced, edges, members, nodes_by_id)
                if ended is not None:
                    break
                for edge in ways_back:
                    came = produced.get(edge["from"], {}).get(edge["output"], [])
                    tally.add(came)
                    gathered += came
        except _Stop as stop:
            self.close_loop(node, started, clock, given, gathered, batches, stop.outcome)
            raise
        except StepFailed as failed:  # what came back is more than a run may hold
            self.close_loop(node, started, clock, given, gathered, batches, None, failed)
            return Outcome("error", failed.message, failed.values or None, loop_id)
        if ended is not None:
            self.close_loop(node, started, clock, given, gathered, batches, ended)
            return ended
        produced[loop_id] = {loops.BATCH: given, loops.DONE: gathered if ways_back else list(given)}
        self.by_name[node["name"]] = item_tools.data_of(produced[loop_id][loops.DONE])
        self.close_loop(node, started, clock, given, produced[loop_id][loops.DONE], batches, None)
        return None

    def close_loop(self, node: dict[str, Any], started: datetime, clock: float, given: list[Any], done: list[Any],
                   batches: int, ended: Outcome | None, failed: StepFailed | None = None) -> None:
        """The loop's record (an error where the run ended in it), then its body's records."""
        _inside, gathered = self.collectors.pop()
        error = _error_of(failed) if failed is not None else None
        if ended is not None:
            error = {"message": STOPPED_IN_BATCH, "values": {"batch": batches}, "item": None, "attempt": 1}
        self.record(node, "error" if error else "success", started, clock, given,
                    {loops.BATCH: given if error is None else given[:0], loops.DONE: done if error is None else []},
                    error, times=batches)
        for entry in gathered.values():
            self.emit(entry)

    def one(self, node: dict[str, Any], is_start: bool, first_items: list[Any], produced: dict[str, Any],
            edges: list[dict[str, Any]], members: set[str]) -> Outcome | None:
        started, clock = self.context.clock(), time.monotonic()
        step = nodes.REGISTRY.get(node["type"])
        outputs_of = step.outputs_of(node.get("params")) if step else ("main",)
        taken = self.reuse.get(node["id"])
        if taken is not None:  # its data from the last run: it does not run again (plan 19)
            outputs = {name: list((taken.get("outputs") or {}).get(name, [])) for name in outputs_of}
            produced[node["id"]] = outputs
            self.by_name[node["name"]] = [one.get("json", {}) for items in outputs.values() for one in items]
            self.record(node, "skipped" if taken.get("status") == "skipped" else "success", started, clock,
                        list(taken.get("input") or []), outputs, taken.get("error"), reused=True)
            return None
        if step is None:
            self.record(node, "error", started, clock, [], {name: [] for name in outputs_of},
                        {"message": UNKNOWN_STEP, "values": {}, "item": None, "attempt": 1})
            return Outcome("error", UNKNOWN_STEP, None, node["id"])
        if is_start:  # a package's input shows what its Run package gave it (the owner, 11. 12.)
            given: list[Any] = list(first_items) if node.get("type") == packages.INPUT else []
            try:
                outputs = {outputs_of[0]: [item_tools.checked(one) for one in first_items]}
            except StepFailed as failed:
                return self.failed(node, started, clock, given, outputs_of, failed)
        else:
            # By input (plan 18: Merge's a and b), and all of them in the order of the step's inputs.
            by_input: dict[str, list[Any]] = {name: [] for name in step.inputs}
            for edge in edges:
                if edge["to"] == node["id"] and edge["from"] in members and not edge.get("disabled"):
                    by_input.setdefault(edge["input"], []).extend(produced.get(edge["from"], {}).get(edge["output"], []))
            given = [one for items in by_input.values() for one in items]
            settings = node.get("settings") if isinstance(node.get("settings"), dict) else {}
            if not given or settings.get("disabled"):
                # each output of its own (the owner, 4. 12.: always to every output); a step with no output (Stop and
                # error) passes nothing on, and one with nothing given gives nothing anywhere
                outputs = {name: list(given) for name in outputs_of}
                try:  # a turned-off step passes on what came, within the same limits (review M9)
                    _Tally().add(given)
                except StepFailed as failed:
                    return self.failed(node, started, clock, given, outputs_of, failed)
                produced[node["id"]] = outputs
                self.by_name[node["name"]] = item_tools.data_of(given)
                self.record(node, "skipped", started, clock, given, outputs, None)
                return None
            try:
                outputs, first_error = self.run_step(node, step, given, by_input)
            except StepFailed as failed:
                return self.failed(node, started, clock, given, outputs_of, failed)
            except WaitForAnswer as waiting:
                return self.paused(node, started, clock, given, outputs_of, produced, waiting)
            except _Stop as stop:  # cut between its items: the step is in the record, as where it stopped
                said = stop.outcome
                self.record(node, "error", started, clock, given, {name: [] for name in outputs_of},
                            {"message": said.error_message or STOPPED_HERE, "values": said.error_values or {},
                             "item": None, "attempt": 1})
                raise
        if is_start:  # what started the run (a step's own outputs are counted as they are made)
            try:
                _Tally().add([one for items in outputs.values() for one in items])
            except StepFailed as failed:
                return self.failed(node, started, clock, given, outputs_of, failed)
        produced[node["id"]] = outputs
        self.by_name[node["name"]] = [one.get("json", {}) for items in outputs.values() for one in items]
        self.record(node, "success", started, clock, given, outputs, None if is_start else first_error)
        return None

    def paused(self, node: dict[str, Any], started: datetime, clock: float, given: list[Any],
               outputs_of: tuple[str, ...], produced: dict[str, Any], waiting: WaitForAnswer) -> Outcome:
        """The run waits at this step (plan 35): no record yet, the snapshot to resume from."""
        made = pause.snapshot(self, node["id"], dict(produced), waiting.kept, waiting.said)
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


def _whole_number(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


class _Tally:
    """The items and bytes a step has given so far: TOO_MUCH_DATA as soon as either passes its
    limit, not after the whole output is made (review of plan 12, I2)."""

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
    return {"message": failed.message, "values": failed.values, "item": getattr(failed, "item", None),
            "attempt": getattr(failed, "attempt", 1)}


def _checked(answer: Any) -> dict[str, list[Any]]:
    if answer is None:
        return {}
    if isinstance(answer, list):
        return {"": [item_tools.checked(one) for one in answer]}
    return {str(name): [item_tools.checked(one) for one in (produced or [])] for name, produced in answer.items()}


def _add(outputs: dict[str, list[Any]], names: tuple[str, ...], produced: dict[str, list[Any]]) -> None:
    for name, items in produced.items():
        outputs.setdefault(name or names[0], []).extend(items)


def run(definition: dict[str, Any], *, start_node_id: str, first_items: list[Any], context: RunContext,
        on_step: Callable[[StepRecord], None], stop_at: str | None = None,
        reuse: dict[str, dict[str, Any]] | None = None, stop_before: bool = False,
        resume: dict[str, Any] | None = None) -> Outcome:
    """From `start_node_id` (giving `first_items`) to `stop_at` (packages.through), `reuse`, `resume` (plans 19, 35)."""
    walker = _Walk(definition, context, on_step, reuse, resume)
    stop_at, stop_before, walker.inside_stop = packages.through(walker.definition, start_node_id, stop_at, stop_before)
    return walker.run(start_node_id, first_items, stop_at, stop_before)
