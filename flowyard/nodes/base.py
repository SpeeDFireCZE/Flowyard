# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a step of a workflow is, as the editor shows it (design of the editor, E3): its type, its
name and what it does, its group, its inputs and outputs and the parameters of its settings window;
and how it runs (design of runs, B2; M14 of design 0.1): run_item() for each item, or run_batch()
for the whole input, given a StepContext.

A parameter is {"name", "label", "kind", "default", "required"?, "choices"?, "hint"?}; kind is one
of KINDS: text, number, switch, choice (one of "choices"), pairs (a list of {"name", "value"}; the window builds their
values by clicking, plan 91, unless "plain_values" says that they are names or the like; a text says "built": True for the same),
json, conditions (a list of {"left", "operator", "right"}, and the "group" of one that is not of the first, plan 94; a choice that
"joins" them says how within a group), workflow (the id of a workflow; plan 20), choices
(several of "choices", kept as the text "mon, wed" in their order; the chosen days of Schedule, 3. 12.; with
"choice_groups" [(label, values)] the editor picks them by groups, plan 73). A text or number field may offer
"suggestions" (values) with "suggestion_labels" (value -> label): picked from a list, anything else typed too; a text
field may say "widget": "time" (a time picker, HH:MM; plan 64). A text field that names a field of the item's data
says "from_input": "field" (a path), "list" (a field holding a list) or "file" (a file of the item), and "several":
True when it takes names separated by commas: the window offers the names the step's input has (plan 65). One that names
a field to be made or set, and pairs whose names are such, say "names_fields": Insert writes a name there, no value (plan 95).
A number is worked out as well when it is one {{ }} (plan 96; NodeType.works_out). It may say its "range": (the lowest, the highest,
the sentence for one the step does not take), and "whole"; "unit": {"param": the choice of its unit, "of": what each makes of 1} when
the range is of another one than chosen; or "within": (lowest, highest), of which the step takes the nearest. One that may be below zero
says "signed": a phone's keys have no minus.
"shown_when" ({"mode": ["at"], ...}, or a list of such, any of which shows it: plan 70): the editor shows the field
only while each of those choices (or switches, plan 35) of the step holds one of the values (3. 12.); its value stays
as it was. "initial" is what the editor writes into a new step where that is not the default: the default is what a step of
before means by saying nothing (plan 95).
A text of a language of its own says what it "holds", for Insert to write a value as that has one (plan 95; settings/insert.js):
"shell" (one word of a command), "sql" and "mysql" (%s, and the value among the step's "parameters"), "jql", "graphql", "address" (what
a name behind its ? is), "exact" (to the letter: a hash).
A text written over lines has "lines" (its field's rows, 4 to 12) and "code" when it is no prose: true for a command, a
query or a page, whose {{ }} are expressions as in any text; "javascript" for the Code step's, a language of its own, which
the editor checks as it is written."""
# Adapted from Flowyard's prototype (same author): a step as a class with its parameters described for the editor's form.
from __future__ import annotations

import dataclasses
import functools
import time
from collections.abc import Container, Iterable, Iterator
from typing import Any, ClassVar

from ..credentials.runtime import request_failed
from ..engine import StepFailed, settings_of
from ..engine import items as item_tools
from ..engine.explained import Explained
from ..engine.expressions import ExpressionError, SafeMapping, default_engine
from ..engine.links import Origins
from ..engine.numbers import number
from ..files import FileRef, FileTooLarge, RunFilesFull
from ..i18n_keys import N_
from ..net import client as http
from ..param_rows import ROW_ID
from ..whole_numbers import is_number

KINDS = ("text", "number", "switch", "choice", "pairs", "json", "conditions", "workflow", "choices",
         "rows",  # rows of a step's own columns (plan 66): {columns: [{name, label, kind, choices?}], max, ids?}
         "form_fields",  # a form's fields (plan 29): [{kind, label, name, required, hint, options}]
         "data_fields",  # the shape of an AI's data (plan 32): [{name, type, description}]
         "people",  # users and groups of the instance (plan 35: Approval): ["user-3", "group-2"]
         "variables", "variable",  # the project's variables (plan 36): several names, or one name
         "package")  # a package of the workflow (plan 38): its id
# named as the step's window names it (TODO: was the parameter's name, "fields"); a *_label value is a key the reader's
# language fills in (i18n.translate_with)
EXPRESSION_FAILED = N_("The setting “{name_label}” could not be worked out: {detail}")
EXPRESSION_EXPLAINED = N_("The setting “{name_label}” could not be worked out, the expression {source}: {why_said}")
NO_CREDENTIAL = N_("Choose a credential.")
NO_FILE = N_("The item has no file “{name}”.")
FILE_GONE = N_("The file “{name}” of the item is gone.")
FILE_TOO_LARGE = N_("The file is larger than {mb} MB.")
RUN_FILES_FULL = N_("The files of this run would take more room together than they may.")
TRANSFER_TOO_LONG = N_("The transfer did not end in time.")
WRONG_KIND = N_("“{name}” is no credential of a kind this step takes.")
GROUPS = ("trigger", "action", "logic", "data")
# What becomes of an item that fails, after its retries (design of runs, B2): the run stops, the item goes on as it
# came, or it goes to the output ERROR with what went wrong
ON_ERROR = ("stop", "continue", "error_output")
ERROR = "error"
CALL_SECONDS = (1, 300)  # how long a call may take


def number_of(param: dict[str, Any], given: Any, known: dict[str, Any], unit: Any = None) -> Any:
    """What the setting of a number gives its step: the number there, or the one its expression gives (plan 96), in the `unit` chosen
    beside it. StepFailed in the words of its range for one the step does not take, and for none where the step needs one."""
    if isinstance(given, str) and "{{" in given:
        found = default_engine.number(given, known)
        if "within" in param:  # of one written there the step takes the nearest by itself, as it always did
            lowest, highest = param["within"]
            nearest = min(max(found, lowest), highest)
            return int(nearest) if param.get("whole") else nearest
    else:  # a text there is of no editor: the number in it, if any
        found = number(given) if isinstance(given, str) else given
    if "range" not in param or (found is None and not param.get("required")):
        return found
    low, high, why = param["range"]
    times = param["unit"]["of"].get(unit, 1) if "unit" in param else 1
    if not is_number(found) or not low <= found * times <= high or (param.get("whole") and found % 1):
        raise StepFailed(why)
    return int(found) if param.get("whole") else found


class NodeType:
    type: ClassVar[str]
    label: ClassVar[str]  # translation key (N_)
    description: ClassVar[str] = ""  # translation key (N_)
    group: ClassVar[str] = "action"  # one of GROUPS; a trigger starts a workflow and takes no input
    section: ClassVar[str | None] = None  # the store's section of its service (plan 69; nodes/sections.py)
    inputs: ClassVar[tuple[str, ...]] = ("main",)
    outputs: ClassVar[tuple[str, ...]] = ("main",)
    # What the canvas writes by an input or output of a step with several (translation keys; plan 18).
    input_labels: ClassVar[dict[str, str]] = {}
    # The credentials a step takes (plan 21), in the node's "credentials" by name: [{"name", "label", "types"}];
    # "shown_when" as a field's, "optional": True when the step runs without one (plan 57: else it is needed)
    credential_slots: ClassVar[list[dict[str, Any]]] = []
    # the version of its params' shape (plan 66: 2 for the steps whose fixed boxes became rows; step_versions.py)
    type_version: ClassVar[int] = 1
    # menus that fill several fields at once (plan 64): {"label", "values": {param: value}}; the menu is not stored
    fill_ins: ClassVar[tuple[dict[str, Any], ...]] = ()
    output_labels: ClassVar[dict[str, str]] = {}
    # A param of rows with ids, each of which is an output, before the step's own `outputs` (Switch's cases; plan 66)
    counted_outputs: ClassVar[str | None] = None
    # outputs a switch param turns off (plan 74: Switch's Other), {output: its param}; on unless the param is False
    optional_outputs: ClassVar[dict[str, str]] = {}
    # Whether the window shows the tab Settings (On error, Retry): not for a step that only fails.
    settings_tab: ClassVar[bool] = True
    params: ClassVar[list[dict[str, Any]]] = []

    @classmethod
    def outputs_of(cls, params: Any) -> tuple[str, ...]:
        """The outputs a step of this type has with these parameters (counted_outputs, optional_outputs); rows that are
        none count as the default ones, as in the editor."""
        given = params if isinstance(params, dict) else {}
        rows = given.get(cls.counted_outputs) if cls.counted_outputs else []
        rows = rows if isinstance(rows, list) else cls.default(cls.counted_outputs)
        ids = [row["id"] for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)
               and ROW_ID.fullmatch(row["id"])]  # the ids a definition may hold (param_rows)
        return tuple(name for name in (*dict.fromkeys(ids), *cls.outputs)
                     if name not in cls.optional_outputs or given.get(cls.optional_outputs[name]) is not False)

    @classmethod
    def outputs_with(cls, node: dict[str, Any]) -> tuple[str, ...]:
        """The outputs this node of the type has: outputs_of, and `error` when its failed items go there."""
        gone = (ERROR,) if settings_of(node).get("on_error") == "error_output" else ()
        return (*cls.outputs_of(node.get("params")), *gone)

    @classmethod
    def is_trigger(cls) -> bool:
        return cls.group == "trigger"

    @classmethod
    def works_out(cls, param: dict[str, Any]) -> bool:
        """Whether a setting that is a number may be an expression too (plan 96): not a start step's, which is read before
        there is an item."""
        return param["kind"] == "number" and not cls.is_trigger()

    @classmethod
    def merged_params(cls, params: dict[str, Any] | None) -> dict[str, Any]:
        """Its parameters with the defaults of those not given; a choice kept as null (by the API, a file) is not given."""
        choices = {param["name"] for param in cls.params if param.get("kind") == "choice"}
        return {**{param["name"]: cls.default(param["name"]) for param in cls.params},
                **{name: value for name, value in (params or {}).items() if value is not None or name not in choices}}

    @classmethod
    def param_named(cls, name: str) -> dict[str, Any]:
        """The parameter `name` as the step describes it; {} of one it does not have."""
        return next((param for param in cls.params if param["name"] == name), {})

    @classmethod
    def default(cls, name: str) -> Any:
        default = cls.param_named(name).get("default")
        return list(default) if isinstance(default, list) else default

    # How the step runs: a step either works item by item (run_item, the default of M14: an item
    # that fails is retried and handled on its own) or on its whole input at once (run_batch, for
    # steps that need all items, such as a merge). Both answer {output: [items]}; a list means the
    # first output. A trigger gives on what started the run (walk.run).
    run_batch: ClassVar[Any] = None
    # A step with run_batch that works item by item when a choice says so (Run a workflow, Each item in a
    # run of its own; review of plan 20, I4): {"param": name, "value": the choice}.
    by_item_when: ClassVar[dict[str, str] | None] = None

    @classmethod
    def by_item(cls, node: dict[str, Any]) -> bool:
        """Whether this node of the step runs item by item (run_item), each item retried and handled on
        its own."""
        if cls.run_batch is None:
            return True
        when = cls.by_item_when
        return when is not None and (node.get("params") or {}).get(when["param"]) == when["value"]

    @classmethod
    def sample_items(cls, node: dict[str, Any]) -> list[dict[str, Any]]:
        """What a trigger gives on when it is started by hand (design of runs, B3): one empty item,
        or what a real start would bring, made up."""
        return [{"json": {}}]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        raise NotImplementedError(cls.type)


@dataclasses.dataclass
class StepContext:
    """What a step sees while it runs: its node in the definition, its input items (all of them, in
    the order of the step's inputs) and the same by input (plan 18: Merge's a and b), the outputs of
    the steps that ran before it by name, and the run (engine.walk.RunContext)."""
    node: dict[str, Any]
    step: type[NodeType]
    items: list[dict[str, Any]]
    run: Any
    steps: dict[str, list[dict[str, Any]]]
    inputs: dict[str, list[dict[str, Any]]] = dataclasses.field(default_factory=dict)
    # Waits seconds, a second at a time; Cancel and the run's deadline end the run (the walk's wait).
    pause: Any = None
    # Kept across the tries of one execution (Retry): what a step already did (Notify: the channels sent).
    kept: dict[str, Any] = dataclasses.field(default_factory=dict)
    # Why a paused step runs again (plan 35): {"reason": "answered" | "expired" | "remind", ...}; None the first time.
    wake: dict[str, Any] | None = None
    # Run package (plan 38): (package id, items) -> what reaches its Package output
    package: Any = None
    # The names of the steps whose data are of another batch of a loop (engine/links.py), and what `origin` keeps meanwhile
    stale: Container[str] = ()
    places: dict[str, Any] = dataclasses.field(default_factory=dict)
    # When a step that counts for long looks again whether the run may go on (each)
    next_look: float = 0.0

    def credential(self, slot: str) -> Any:
        """The values of the credential chosen for `slot` (the node's "credentials"), for this run's
        environment, with .hosts and .kind (credentials.runtime.Values); StepFailed without one."""
        chosen = (self.node.get("credentials") or {}).get(slot)
        if chosen is None:
            raise StepFailed(NO_CREDENTIAL)
        values = self.run.credential(chosen)
        types = next((one["types"] for one in self.step.credential_slots if one["name"] == slot), [])
        if values.kind not in types:  # the kind the slot takes (review of plan 21)
            raise StepFailed(WRONG_KIND, name=values.name)
        return values

    def open(self, item: dict[str, Any], name: str) -> tuple[FileRef, Any]:
        """The item's file `name`, open to read."""
        ref = (item.get("binary") or {}).get(name)
        if not isinstance(ref, dict):
            raise StepFailed(NO_FILE, name=name)
        ref = FileRef.from_json(ref)
        try:
            return ref, self.run.open_file(ref)
        except FileNotFoundError:
            raise StepFailed(FILE_GONE, name=name) from None

    def each(self, items: Iterable[Any]) -> Iterator[Any]:
        """The items, for a step that counts over all of them at once: now and then it looks whether the run may go on, and ends with it.
        Or the names of fields: with thousands of them a single item takes minutes."""
        for one in items:
            if self.pause is not None and time.monotonic() >= self.next_look:
                self.pause(0)
                self.next_look = time.monotonic() + LOOK_EVERY
            yield one

    def over(self) -> bool:
        """Whether the run's time is up or it is cancelled."""
        return time.monotonic() > self.run.deadline or self.run.cancelled()

    def look(self) -> None:
        """Between the parts of a transfer: StepFailed once the run is over."""
        if self.over():
            raise StepFailed(TRANSFER_TOO_LONG)

    def save(self, stream: Any, name: str, mime: str) -> dict[str, Any]:
        """The stream as a file of the run, as an item refers to it: read as it goes to the disk, within the run's caps,
        its time and its Cancel."""
        try:
            return self.run.save_file(Watched(stream, self), name, mime).to_json()
        except FileTooLarge as large:
            raise StepFailed(FILE_TOO_LARGE, mb=large.limit // 2**20) from None
        except RunFilesFull:
            raise StepFailed(RUN_FILES_FULL) from None

    def seconds(self, given: Any) -> float:
        """How long a call may take: what its step says within 1 to 300 seconds (30 when that is no number), and never
        past the run's end."""
        found = number(given)
        lowest, highest = CALL_SECONDS
        return max(1.0, min(max(30 if found is None else found, lowest), highest, self.run.deadline - time.monotonic()))

    def call(self, method: str, url: Any, *, seconds: Any, hidden: list[str], **more: Any) -> http.Answer:
        """One HTTP call of the step (net.client.send, `more` as there): within `seconds`, ended with the run, to
        the hosts the instance allows; a file it gives is the run's. StepFailed in words without `hidden`."""
        try:
            return http.send(method, url, timeout=self.seconds(seconds), stopped=self.over,
                             allowed=self.run.allowed_hosts, **{"to_file": self.save, "params": [], "headers": [], **more})
        except http.RequestFailed as failed:
            raise request_failed(failed, hidden) from None

    def log(self, lines: list[Any], left: int = 0) -> None:
        """Lines for the step's record, its console (plan 39): Code's own as texts, a step's as {message, values}, a
        sentence for the reader's language; at most MAX_LOG_LINES a step, the rest counted."""
        kept = self.run.shared.setdefault("logs", {}).setdefault(self.node["id"], {"lines": [], "left": 0})
        room = max(0, MAX_LOG_LINES - len(kept["lines"]))
        kept["lines"] += lines[:room]
        kept["left"] += max(0, len(lines) - room) + max(0, int(left))

    def say(self, message: str, **values: Any) -> None:
        """A sentence (N_) in the step's console: what a person should know of a step that did its work."""
        self.log([{"message": message, "values": values}])

    def close(self) -> None:
        end_kept(self.kept)

    @functools.cached_property
    def items_data(self) -> list[dict[str, Any]]:
        """`items` in expressions, made once a step (audit of 24. 12.: for every parameter of every item, a step took time
        by the square of its items)."""
        return item_tools.data_of(self.items)

    @functools.cached_property
    def params(self) -> dict[str, Any]:
        return self.step.merged_params(self.node.get("params"))

    def raw(self, name: str) -> Any:
        return self.params.get(name)

    def expression_context(self, index: int) -> dict[str, Any]:
        one = self.items[index] if 0 <= index < len(self.items) else {"json": {}}
        run = self.run
        return {"json": one.get("json", {}), "binary": item_tools.files_of(one), "index": index,
                "items": self.items_data, "steps": self.steps, "origin": Origins(one, self.steps, self.stale, self.places),
                "workflow": {"id": run.workflow_id, "name": run.workflow_name},
                "execution": {"id": run.execution_id, "environment": run.environment,
                              "started_at": run.started_at.isoformat()},
                "now": run.clock(), "vars": ProjectVars(run)}

    def param(self, name: str, index: int = 0, more: dict[str, Any] | None = None, *, dates: bool = False) -> Any:
        """The value of the parameter `name` for the item `index`, its {{ }} worked out (with `more` names: HTTP
        Request's own mark of its secret, plan 80; `dates` as the engine's evaluate has it); of the kind number a number
        the step takes (number_of)."""
        param = self.step.param_named(name)
        given, known = self.raw(name), {**self.expression_context(index), **(more or {})}
        try:
            if param.get("kind") == "number":
                return number_of(param, given, known, self.param(param["unit"]["param"], index) if "unit" in param else None)
            return default_engine.evaluate(given, known, dates=dates)
        except ExpressionError as error:
            label = param.get("label", name)
            if isinstance(error, Explained):
                raise StepFailed(EXPRESSION_EXPLAINED, **error.said(), name_label=label) from None
            raise StepFailed(EXPRESSION_FAILED, name_label=label, detail=error.detail) from None

    def text(self, name: str, index: int = 0, otherwise: str = "") -> str:
        """The parameter as one trimmed text (a name, a path, a key); `otherwise` when it is empty."""
        return str(self.param(name, index) or "").strip() or otherwise


def end_kept(kept: dict[str, Any]) -> None:
    """What was kept and runs on (a process apart: Code's of a step, the pages' of a run) ends now, not when it is
    collected."""
    for one in kept.values():
        if hasattr(one, "ended"):
            one.ended()


class Watched:
    """A readable stream whose every read first looks at the run (review of plan 22)."""

    def __init__(self, stream: Any, ctx: StepContext) -> None:
        self.stream, self.ctx = stream, ctx

    def read(self, size: int = -1) -> bytes:
        self.ctx.look()
        return self.stream.read(size)


MAX_LOG_LINES = 200  # a step's console lines (plan 39)
LOOK_EVERY = 0.25  # seconds
LINES_LEFT_OUT = N_("… {count} more lines were left out")


def take_log(run: Any, node_id: str) -> list[Any] | None:
    """The console of a step for its record; taken, so its next record starts afresh. The last line says how many were
    left out."""
    found = run.shared.get("logs", {}).pop(node_id, None)
    if not found:
        return None
    return found["lines"] + ([{"message": LINES_LEFT_OUT, "values": {"count": found["left"]}}] if found["left"] else [])


class ProjectVars(SafeMapping):
    """`vars` in expressions (plan 39): the project's variables as the run's environment has them, read once per run
    at the first use (RunContext.shared["vars"]; Write variable keeps it current); empty without a project. The run
    is kept where no expression reaches it (security audit of 12. 12.: as `run` it gave {{ vars.run.credential(7) }})."""

    __slots__ = ("_run",)

    def __init__(self, run: Any) -> None:
        self._run = run

    def _all(self) -> dict[str, Any]:
        shared, read = self._run.shared, self._run.variables
        if "vars" not in shared:
            shared["vars"] = dict(read("read", [])) if read is not None else {}
        return shared["vars"]

    def __getitem__(self, name: str) -> Any:
        return self._all()[name]

    def __iter__(self) -> Any:
        return iter(self._all())

    def __len__(self) -> int:
        return len(self._all())


# The switch of the starts that happen by themselves, saved with the version (plan 28b; the owner, 30. 11.)
UAT_TOO = {"name": "uat_too", "label": N_("Run in UAT too"), "kind": "switch", "default": False,
           "hint": N_("Production runs it always while it is on; UAT only with this.")}


def uat_too(node: dict[str, Any], environment: str) -> bool:
    """Whether a start that happens by itself (Schedule, Email received) runs in `environment`: production always
    while it is on, UAT only with the step's Run in UAT too (plan 28b)."""
    return environment == "production" or bool((node.get("params") or {}).get("uat_too"))
