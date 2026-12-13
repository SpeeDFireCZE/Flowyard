# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a step of a workflow is, as the editor shows it (design of the editor, E3): its type, its
name and what it does, its group, its inputs and outputs and the parameters of its settings window;
and how it runs (design of runs, B2; M14 of design 0.1): run_item() for each item, or run_batch()
for the whole input, given a StepContext.

A parameter is {"name", "label", "kind", "default", "required"?, "choices"?, "hint"?}; kind is one
of KINDS: text, number, switch, choice (one of "choices"), pairs (a list of {"name", "value"}),
json, conditions (a list of {"left", "operator", "right"}), workflow (the id of a workflow; plan 20), choices
(several of "choices", kept as the text "mon, wed" in their order; the chosen days of Schedule, 3. 12.; with
"choice_groups" [(label, values)] the editor picks them by groups, plan 73). A text or number field may offer
"suggestions" (values) with "suggestion_labels" (value -> label): picked from a list, anything else typed too; a text
field may say "widget": "time" (a time picker, HH:MM; plan 64). A text field that names a field of the item's data
says "from_input": "field" (a path), "list" (a field holding a list) or "file" (a file of the item), and "several":
True when it takes names separated by commas: the window offers the names the step's input has (plan 65).
"shown_when" ({"mode": ["at"], ...}, or a list of such, any of which shows it: plan 70): the editor shows the field
only while each of those choices (or switches, plan 35) of the step holds one of the values (3. 12.); its value stays
as it was.
A text written over lines has "lines" (its field's rows, 4 to 12) and, when it is code, "code": true."""
# Adapted from the prototype (spike/flowyard_spike/engine/registry.py, same author): a step as a
# class with its parameters described for the editor's form.
from __future__ import annotations

import dataclasses
from typing import Any, ClassVar

from ..engine import StepFailed
from ..engine.expressions import ExpressionError, SafeMapping, default_engine
from ..i18n_keys import N_
from ..param_rows import ROW_ID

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
# The same, as the runs before 3. 12. recorded it: kept, so their records are still read in Czech (review, 15)
OLDER_EXPRESSION_FAILED = N_("The setting “{name}” could not be worked out: {detail}")
NO_CREDENTIAL = N_("Choose a credential.")
NO_CREDENTIALS_HERE = N_("A credential is used only in a run on the server.")
WRONG_KIND = N_("“{name}” is no credential of a kind this step takes.")
GROUPS = ("trigger", "action", "logic", "data")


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
    # A choice that says how many of the numbered outputs ("1", "2", …) a step uses (Switch's cases; plan 53): the
    # others are not there (no edge, no data, not drawn); outputs named otherwise always are.
    counted_outputs: ClassVar[str | None] = None
    # outputs a switch param turns off (plan 74: Switch's Other), {output: its param}; on unless the param is False
    optional_outputs: ClassVar[dict[str, str]] = {}
    # Whether the window shows the tab Settings (On error, Retry): not for a step that only fails.
    settings_tab: ClassVar[bool] = True
    params: ClassVar[list[dict[str, Any]]] = []
    former_params: ClassVar[dict[str, type]] = {}  # settings it had once, their type: still saved, never shown

    @classmethod
    def outputs_of(cls, params: Any) -> tuple[str, ...]:
        """The outputs a step of this type has with these parameters (counted_outputs, optional_outputs); a value that
        is not one of the choice's (as "²", "٣", "0" or 3: review of plans 51-54, I4) counts as its default, as in the
        editor."""
        given = params if isinstance(params, dict) else {}
        return tuple(name for name in cls._counted(params)
                     if name not in cls.optional_outputs or given.get(cls.optional_outputs[name]) is not False)

    @classmethod
    def _counted(cls, params: Any) -> tuple[str, ...]:
        if cls.counted_outputs is None:
            return cls.outputs
        choice = next(param for param in cls.params if param["name"] == cls.counted_outputs)
        value = params.get(cls.counted_outputs) if isinstance(params, dict) else None
        if choice["kind"] == "rows":  # rows with ids (plan 66: Switch's cases): their ids, then the step's own outputs
            rows = value if isinstance(value, list) else choice["default"]
            ids = [row["id"] for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)
                   and ROW_ID.fullmatch(row["id"])]  # the ids a definition may hold (param_rows), as the editor's
            return (*dict.fromkeys(ids), *cls.outputs)
        count = int(value if value in choice["choices"] else choice["default"])
        return tuple(name for name in cls.outputs if not name.isdigit() or int(name) <= count)

    @classmethod
    def is_trigger(cls) -> bool:
        return cls.group == "trigger"

    @classmethod
    def required(cls) -> list[str]:
        return [param["name"] for param in cls.params if param.get("required")]

    @classmethod
    def merged_params(cls, params: dict[str, Any] | None) -> dict[str, Any]:
        """Its parameters with the defaults of those not given."""
        return {**{param["name"]: cls.default(param["name"]) for param in cls.params}, **(params or {})}

    @classmethod
    def default(cls, name: str) -> Any:
        for param in cls.params:
            if param["name"] == name:
                default = param.get("default")
                return list(default) if isinstance(default, list) else default
        return None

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

    def credential(self, slot: str) -> Any:
        """The values of the credential chosen for `slot` (the node's "credentials"), for this run's
        environment, with .hosts and .kind (credentials.runtime.Values); StepFailed without one."""
        chosen = (self.node.get("credentials") or {}).get(slot)
        if chosen is None:
            raise StepFailed(NO_CREDENTIAL)
        if getattr(self.run, "credential", None) is None:
            raise StepFailed(NO_CREDENTIALS_HERE)
        values = self.run.credential(chosen)
        types = next((one["types"] for one in self.step.credential_slots if one["name"] == slot), [])
        if getattr(values, "kind", None) not in types:  # the kind the slot takes (review of plan 21)
            raise StepFailed(WRONG_KIND, name=getattr(values, "name", ""))
        return values

    def log(self, lines: list[Any], left: int = 0) -> None:
        """Lines for the step's record (Code's console, plan 39): at most MAX_LOG_LINES a step, the rest counted."""
        kept = self.run.shared.setdefault("logs", {}).setdefault(self.node["id"], {"lines": [], "left": 0})
        room = max(0, MAX_LOG_LINES - len(kept["lines"]))
        kept["lines"] += [str(line)[:MAX_LOG_LINE] for line in lines[:room]]
        kept["left"] += max(0, len(lines) - room) + max(0, int(left))

    def raw(self, name: str) -> Any:
        params = self.node.get("params") or {}
        return params[name] if name in params else self.step.default(name)

    def expression_context(self, index: int) -> dict[str, Any]:
        from ..engine import items as item_tools  # the engine's helpers; no cycle at import

        one = self.items[index] if 0 <= index < len(self.items) else {"json": {}}
        run = self.run
        return {"json": one.get("json", {}), "binary": item_tools.files_of(one), "index": index,
                "items": item_tools.data_of(self.items), "steps": self.steps,
                "workflow": {"id": run.workflow_id, "name": run.workflow_name},
                "execution": {"id": run.execution_id, "environment": run.environment,
                              "started_at": run.started_at.isoformat()},
                "now": run.clock(), "vars": ProjectVars(run)}

    def param(self, name: str, index: int = 0, more: dict[str, Any] | None = None) -> Any:
        """The value of the parameter `name` for the item `index`, its {{ }} worked out (with `more` names: HTTP
        Request's own mark of its secret, plan 80)."""
        try:
            return default_engine.evaluate(self.raw(name), {**self.expression_context(index), **(more or {})})
        except ExpressionError as error:
            label = next((param["label"] for param in self.step.params if param["name"] == name), name)
            raise StepFailed(EXPRESSION_FAILED, name_label=label, detail=str(error)) from None


MAX_LOG_LINES = 200  # a step's console lines (plan 39), each at most MAX_LOG_LINE characters
MAX_LOG_LINE = 1000


def take_log(run: Any, node_id: str) -> list[str] | None:
    """The lines a step wrote (Code's console, plan 39), for its record; taken, so a step's next record starts afresh.
    A last line says how many were left out."""
    found = (getattr(run, "shared", None) or {}).get("logs", {}).pop(node_id, None)
    if not found:
        return None
    return found["lines"] + ([f"… {found['left']} more lines left out"] if found["left"] else []) or None


class ProjectVars(SafeMapping):
    """`vars` in expressions (plan 39): the project's variables as the run's environment has them, read once per run
    at the first use (RunContext.shared["vars"]; Write variable keeps it current); empty without a project. The run
    is kept where no expression reaches it (security audit of 12. 12.: as `run` it gave {{ vars.run.credential(7) }})."""

    __slots__ = ("_run",)

    def __init__(self, run: Any) -> None:
        self._run = run

    def _all(self) -> dict[str, Any]:
        shared = getattr(self._run, "shared", None)
        if shared is None:
            return {}
        if "vars" not in shared:
            read = getattr(self._run, "variables", None)
            shared["vars"] = dict(read("read", [])) if read is not None else {}
        return shared["vars"]

    def __getitem__(self, name: str) -> Any:
        return self._all()[name]

    def __iter__(self) -> Any:
        return iter(self._all())

    def __len__(self) -> int:
        return len(self._all())


def uat_too(node: dict[str, Any], environment: str) -> bool:
    """Whether a start that happens by itself (Schedule, Email received) runs in `environment`: production always
    while it is on, UAT only with the step's Run in UAT too (plan 28b)."""
    return environment == "production" or bool((node.get("params") or {}).get("uat_too"))
