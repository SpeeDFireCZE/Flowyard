# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps that steer a flow (spec 2026-11-29-flowyard-more-steps-design.md; design 0.1, 6.4):
No operation, Stop and error, Filter, Switch and Wait. Designed for Flowyard (clean room)."""
from __future__ import annotations

import itertools
from collections.abc import Iterator
from typing import Any

from ..engine import StepFailed
from ..engine.fields import at
from ..engine.items import Linked
from ..engine.loops import MAX_BATCH
from ..engine.order import join_key
from ..files import free_name
from ..i18n_keys import N_
from .base import NodeType, StepContext
from .conditions import COMBINE, CONDITIONS, OPERATOR, SEEKING, UNARY, compare, hold
from .data import data_of, tell_unknown
from .values import is_empty, nothing, text

STOPPED_WITH = N_("Stopped with the error: {text}")
BAD_SECONDS = N_("Wait 0 to 300 seconds.")
BAD_BATCH = N_("A batch has 1 to 10 000 items.")
MAX_WAIT = 300


class NoOp(NodeType):
    """Passes its items on as they came: a place to join lines or to leave a note in its name."""
    type = "noOp"
    label = N_("No operation")
    description = N_("Passes its items on as they came.")
    group = "logic"

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        return {"main": list(ctx.items)}


class StopAndError(NodeType):
    """Ends the run with an error in its own words (the first item's {{ }} worked out). A batch step:
    the whole step fails, so On error and Retry do not apply (the tab Settings is not shown)."""
    type = "stopAndError"
    label = N_("Stop and error")
    description = N_("Ends the run with an error in your words.")
    group = "logic"
    outputs = ()
    settings_tab = False
    params = [{"name": "message", "label": N_("Error"), "kind": "text", "default": "", "required": True,
               "hint": N_("What the run's error says (an expression reads the first item).")}]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        raise StepFailed(STOPPED_WITH, text=text(ctx.param("message", 0)))


class Filter(NodeType):
    """Keeps the items that meet its conditions (IF's conditions and All/Any); the others go nowhere."""
    type = "filter"
    label = N_("Filter")
    description = N_("Keeps the items that meet the conditions.")
    group = "data"
    params = [CONDITIONS, COMBINE]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        rows = ctx.param("conditions", index)  # none keeps every item, whatever they combine (review of plan 18, M2)
        return {"main": [item] if not rows or hold(rows, ctx.param("combine", index)) else []}


class Switch(NodeType):
    """Sends each item to the output of the first case whose condition its value meets (as IF's), else to
    Other; an empty case matches nothing. Its cases are rows (plan 66: up to 25), each with an id of its own that is
    its output, so a case keeps its connections while others are added, removed or moved; version 1's cases
    1–10 kept their numbers (step_versions.py)."""
    type = "switch"
    type_version = 3  # plan 76: a condition for each case
    label = N_("Switch")
    description = N_("Sends each item to the output of the first case whose condition its value meets.")
    group = "logic"
    outputs = ("other",)  # after the cases' own (outputs_of)
    output_labels = {"other": N_("Other#an output of Switch")}
    counted_outputs = "cases"
    optional_outputs = {"other": "other"}  # plan 74: Other can be turned off
    params = [
        {"name": "value", "label": N_("Value"), "kind": "text", "default": "", "required": True, "built": True,
         "hint": N_("What the cases are compared with (usually an expression).")},
        {"name": "cases", "label": N_("Cases"), "kind": "rows", "max": 25, "ids": True,
         "default": [{"id": str(number), "operator": "equals", "value": ""} for number in range(1, 5)],
         "columns": [OPERATOR, {"name": "value", "label": N_("Case"), "kind": "text"}]},
        {"name": "other", "label": N_("Output Other"), "kind": "switch", "default": True,
         "hint": N_("Off: an item no case matches goes nowhere.")},
        # what names its outputs on the canvas (the owner, 9. 12. 2026): a case's text, or its number; the run never
        # reads it
        {"name": "labels", "label": N_("Outputs on the canvas"), "kind": "choice", "choices": ["value", "number"],
         "choice_labels": {"value": N_("The case's text"), "number": N_("The case's number")}, "default": "value",
         "hint": N_("An empty case shows its number; a long text is cut and shown whole on hover.")},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        value = ctx.param("value", index)
        for row in ctx.param("cases", index) or []:
            wanted, operator = row.get("value"), row.get("operator") or "equals"
            # an empty case holds for nothing, but is empty and is not empty, which need no value (plan 76), and where a blank is looked for
            if (operator in UNARY or not is_empty(wanted) or (wanted and operator in SEEKING)) and compare(operator, value, wanted):
                return {str(row["id"]): [item]}
        return {} if ctx.param("other", index) is False else {"other": [item]}  # Other off (plan 74): nowhere


class Wait(NodeType):
    """Waits a number of seconds in the worker, a second at a time (Cancel and the run's deadline cut
    it, as the wait before a retry), then passes its items on. Design 0.1: up to 5 minutes."""
    type = "wait"
    label = N_("Wait")
    description = N_("Waits a number of seconds, then passes its items on.")
    group = "logic"
    params = [{"name": "seconds", "label": N_("Seconds"), "kind": "number", "range": (0, MAX_WAIT, BAD_SECONDS), "default": 5,
               "required": True, "hint": N_("0 to 300.")}]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        ctx.pause(float(ctx.param("seconds")))
        return {"main": list(ctx.items)}


NO_FIELD = N_("Name the field to join by.")


def _together(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    """The fields of both, the second's winning; an object of both holds what is in either."""
    made = dict(first)
    for name, value in second.items():
        both = isinstance(value, dict) and isinstance(made.get(name), dict)
        made[name] = _together(made[name], value) if both else value
    return made


def _joined(first: dict[str, Any], second: dict[str, Any], objects: bool) -> dict[str, Any]:
    """Two items as one: the fields of both, the second's winning (`objects`: those in both put together), and the files of
    both: one of the first with the name of another of the second goes under a free name (file_2), as every download is
    called "file"."""
    files = dict(second.get("binary") or {})
    for name, ref in (first.get("binary") or {}).items():
        if ref not in files.values():  # the same file came along both branches
            files[free_name(name, files)] = ref
    data = _together(data_of(first), data_of(second)) if objects else {**data_of(first), **data_of(second)}
    return Linked({"json": data, **({"binary": files} if files else {})}, of=(first, second))


Pairs = Iterator[tuple[dict[str, Any] | None, dict[str, Any] | None]]  # an item of A, one of B; None: it has no partner


def _by_field(ctx: StepContext, first: list[dict[str, Any]], second: list[dict[str, Any]], field: str, every: bool) -> Pairs:
    """Each item of the first with the first of the second whose field has the same value, or with `every` one of them; one
    without a value has no partner: customers without an e-mail were joined with each other (audit of 24. 12. 2026). Then
    those of the second nobody met."""
    partners: dict[Any, list[int]] = {}  # their places: the very same item may come by two ways
    for place, other in enumerate(ctx.each(second)):
        value = at(data_of(other), field)
        if not nothing(value):
            partners.setdefault(join_key(value), []).append(place)
    met: set[int] = set()
    for one in first:
        value = at(data_of(one), field)
        found = [] if nothing(value) else partners.get(join_key(value), [])
        for place in found if every else found[:1]:
            met.add(place)
            yield one, second[place]
        if not found:
            yield one, None
    yield from ((None, other) for place, other in enumerate(second) if place not in met)


def _paired(pairs: Pairs, unpaired: str, objects: bool) -> Iterator[dict[str, Any]]:
    """Each pair as one item; one without a partner as it is, where those of its side are kept."""
    for one, other in pairs:
        if one and other:
            yield _joined(one, other, objects)
        elif unpaired in ("both", "a" if one else "b"):
            yield one or other


class Merge(NodeType):
    """Joins two branches (design 0.1, M15): Append (A's items, then B's), By position (the n-th of A
    with the n-th of B) or By a field (each item of A with the first of B whose field has the same
    value, or with each such one). An item without a partner is left out unless it is to be kept (plan 89,
    task 8). Require both: nothing when one side gave nothing. A side that was skipped gave nothing."""
    type = "merge"
    label = N_("Merge")
    description = N_("Joins the items of two branches.")
    group = "data"
    inputs = ("a", "b")
    input_labels = {"a": N_("A#an input of Merge"), "b": N_("B#an input of Merge")}
    params = [
        {"name": "mode", "label": N_("Join"), "kind": "choice", "choices": ["append", "position", "field"],
         "choice_labels": {"append": N_("A, then B"), "position": N_("By position"), "field": N_("By a field")},
         "default": "append"},
        {"name": "field", "from_input": "field",
         "label": N_("Field"), "kind": "text", "default": "", "shown_when": {"mode": ["field"]}, "required": True,
         "hint": N_("Its name, a dot for depth, e.g. customer.id; 42 meets \"42\".")},
        {"name": "matches", "label": N_("When more items of B match"), "kind": "choice", "choices": ["first", "all"],
         "choice_labels": {"first": N_("Take the first of them"), "all": N_("An item for each of them")}, "default": "first",
         "shown_when": {"mode": ["field"]}},
        {"name": "unpaired", "label": N_("Items without a partner"), "kind": "choice", "choices": ["drop", "a", "b", "both"],
         "choice_labels": {"drop": N_("Leave them out"), "a": N_("Keep those of A"), "b": N_("Keep those of B"),
                           "both": N_("Keep them all")}, "default": "drop", "shown_when": {"mode": ["position", "field"]}},
        {"name": "objects", "label": N_("Put objects of the same name together"), "kind": "switch", "default": False,
         "shown_when": {"mode": ["position", "field"]}, "hint": N_("Off: the one of B takes the place of A's.")},
        {"name": "require_both", "label": N_("Only when both branches give items"), "kind": "switch", "default": False},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        first, second = ctx.inputs.get("a", []), ctx.inputs.get("b", [])
        if ctx.param("require_both", 0) and (not first or not second):
            return {"main": []}
        mode = ctx.param("mode", 0)
        if mode == "position":
            pairs: Pairs = itertools.zip_longest(first, second)
        elif mode == "field":
            field = ctx.text("field")
            if not field:
                raise StepFailed(NO_FIELD)
            tell_unknown(ctx, [field])
            pairs = _by_field(ctx, first, second, field, ctx.param("matches", 0) == "all")
        else:
            return {"main": [*first, *second]}
        return {"main": _paired(ctx.each(pairs), ctx.param("unpaired", 0), bool(ctx.param("objects", 0)))}


class Loop(NodeType):
    """Loop in batches (plan 20): the steps after Batch run once for each batch of the items; what comes
    back into Back is gathered, and after the last batch Done gives it (with no way back, the items as
    they came). The engine walks it itself (engine/walk.py, engine/loops.py)."""
    type = "loop"
    label = N_("Loop in batches")
    description = N_("Runs the steps after it once for each batch of the items.")
    group = "logic"
    inputs = ("main", "back")
    input_labels = {"main": N_("Items#an input of Loop in batches"), "back": N_("Back#an input of Loop in batches")}
    outputs = ("batch", "done")
    output_labels = {"batch": N_("Batch#an output of Loop in batches"), "done": N_("Done#an output of Loop in batches")}
    settings_tab = False  # no retry or On error of its own: its steps have theirs (review of plan 20, M4)
    params = [{"name": "batch_size", "label": N_("Batch size"), "kind": "number", "range": (1, MAX_BATCH, BAD_BATCH), "whole": True,
               "default": 10, "required": True, "hint": N_("1 to 10 000 items in a batch.")}]


class CalledByWorkflow(NodeType):
    """When a workflow calls (plan 20): the run's items are what the calling step sent; a run by hand
    gives one empty item. Who may call: workflows of this project, or any workflow (runs/calls.py)."""
    type = "calledByWorkflow"
    label = N_("When a workflow calls")
    description = N_("Starts the workflow when the step Run a sub-workflow of another one runs it.")
    group = "trigger"
    inputs = ()
    params = [{"name": "callers", "label": N_("Who may call"), "kind": "choice", "choices": ["project", "any"],
               "choice_labels": {"project": N_("Workflows of this project"), "any": N_("Any workflow")},
               "default": "project"}]


class RunWorkflow(NodeType):
    """Run a workflow (plan 20): sends the items to a workflow that starts with When a workflow calls, in
    one run or a run for each item; waiting, it gives what that run's last step gave, else its own items.
    The run's call (RunContext.call_workflow) finds the version, checks who may call and the depth."""
    type = "runWorkflow"
    label = N_("Run a sub-workflow")  # the owner, 30. 11. (was Run a workflow; its type stays runWorkflow)
    description = N_("Sends the items to another workflow and gives what it gave back.")
    group = "logic"
    params = [
        {"name": "workflow", "label": N_("Workflow"), "kind": "workflow", "default": None, "required": True,
         "hint": N_("One that starts with When a workflow calls.")},
        {"name": "send", "label": N_("Send"), "kind": "choice", "choices": ["all", "each"],
         "choice_labels": {"all": N_("All items in one run"), "each": N_("Each item in a run of its own")},
         "default": "all"},
        {"name": "wait", "label": N_("Wait for it"), "kind": "switch", "default": True,
         "hint": N_("On: the step gives what the run's last step gave. Off: it starts the run and passes its items on.")},
    ]

    by_item_when = {"param": "send", "value": "each"}  # each item retried and handled on its own (I4)

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:  # All items in one run
        wait = ctx.param("wait", 0) is not False
        given = ctx.run.call_workflow(ctx.param("workflow", 0), list(ctx.items), wait)
        return {"main": given if wait else list(ctx.items)}

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:  # Each item in a run of its own
        wait = ctx.param("wait", index) is not False
        given = ctx.run.call_workflow(ctx.param("workflow", index), [item], wait)
        return {"main": given if wait else [item]}


STEPS: tuple[type[NodeType], ...] = (NoOp, StopAndError, Filter, Switch, Wait, Merge, Loop, CalledByWorkflow,
                                       RunWorkflow)
