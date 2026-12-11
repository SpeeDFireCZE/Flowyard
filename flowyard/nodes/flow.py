# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps that steer a flow (spec 2026-11-29-flowyard-more-steps-design.md; design 0.1, 6.4):
No operation, Stop and error, Filter, Switch and Wait. Designed for Flowyard (clean room)."""
from __future__ import annotations

import json
from typing import Any

from ..engine import StepFailed
from ..i18n_keys import N_
from .base import NodeType, StepContext
from .data import _MISSING, at
from .steps import OPERATOR_LABELS, OPERATORS, UNARY, _bool_text, _number, compare, is_empty

STOPPED_WITH = N_("Stopped with the error: {text}")
BAD_SECONDS = N_("Wait 1 to 300 seconds.")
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
        message = ctx.param("message", 0)
        raise StepFailed(STOPPED_WITH, text="" if message is None else str(message)[:500])


def _passes(ctx: StepContext, index: int) -> bool:
    found = [compare(row.get("operator", "equals"), row.get("left"), row.get("right"))
             for row in ctx.param("conditions", index) or [] if isinstance(row, dict)]
    if not found:  # no condition keeps every item, whatever they combine (review of plan 18, M2)
        return True
    return all(found) if ctx.param("combine", index) != "any" else any(found)


class Filter(NodeType):
    """Keeps the items that meet its conditions (IF's conditions and All/Any); the others go nowhere."""
    type = "filter"
    label = N_("Filter")
    description = N_("Keeps the items that meet the conditions.")
    group = "data"
    params = [
        {"name": "conditions", "label": N_("Conditions"), "kind": "conditions", "default": [],
         "choices": OPERATORS, "choice_labels": OPERATOR_LABELS},
        {"name": "combine", "label": N_("Combine"), "kind": "choice", "choices": ["all", "any"],
         "choice_labels": {"all": N_("All conditions"), "any": N_("Any condition")}, "default": "all"},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        return {"main": [item] if _passes(ctx, index) else []}


class Switch(NodeType):
    """Sends each item to the output of the first case equal to its value (as IF's "equals"), else to
    Other; an empty case matches nothing. Its cases are rows (plan 66: up to 25), each with an id of its own that is
    its output, so a case keeps its connections while others are added, removed or moved; version 1's cases
    1–10 kept their numbers (step_versions.py)."""
    type = "switch"
    type_version = 3  # plan 76: a condition for each case
    label = N_("Switch")
    description = N_("Sends each item to the output of the first case equal to its value.")
    group = "logic"
    outputs = ("other",)  # after the cases' own (outputs_of)
    output_labels = {"other": N_("Other#an output of Switch")}
    counted_outputs = "cases"
    optional_outputs = {"other": "other"}  # plan 74: Other can be turned off
    params = [
        {"name": "value", "label": N_("Value"), "kind": "text", "default": "", "required": True,
         "hint": N_("What the cases are compared with (usually an expression).")},
        {"name": "cases", "label": N_("Cases"), "kind": "rows", "max": 25, "ids": True,
         "default": [{"id": str(number), "operator": "equals", "value": ""} for number in range(1, 5)],
         "columns": [{"name": "operator", "label": N_("Condition"), "kind": "choice", "choices": OPERATORS,
                      "choice_labels": OPERATOR_LABELS},
                     {"name": "value", "label": N_("Case"), "kind": "text"}]},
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
            if not isinstance(row, dict):
                continue
            wanted, operator = row.get("value"), row.get("operator") or "equals"
            # an empty case holds for nothing, but is empty and is not empty, which need no value (plan 76)
            if (operator in UNARY or not is_empty(wanted)) and compare(operator, value, wanted):
                return {str(row["id"]): [item]}
        return {} if ctx.param("other", index) is False else {"other": [item]}  # Other off (plan 74): nowhere


class Wait(NodeType):
    """Waits a number of seconds in the worker, a second at a time (Cancel and the run's deadline cut
    it, as the wait before a retry), then passes its items on. Design 0.1: up to 5 minutes."""
    type = "wait"
    label = N_("Wait")
    description = N_("Waits a number of seconds, then passes its items on.")
    group = "logic"
    params = [{"name": "seconds", "label": N_("Seconds"), "kind": "number", "default": 5, "required": True,
               "hint": N_("1 to 300.")}]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        seconds = _number(ctx.param("seconds", 0))  # a number, or its text (review of plan 18, M13)
        if seconds is None or not 1 <= seconds <= MAX_WAIT:
            raise StepFailed(BAD_SECONDS)
        ctx.pause(float(seconds))
        return {"main": list(ctx.items)}


NO_FIELD = N_("Name the field to join by.")


def _join_key(value: Any) -> str:
    """A value as Merge By a field compares it, as IF's equals does: 42 meets "42", true meets "true"
    (review of plan 18, I5)."""
    if isinstance(value, bool):
        return f"b:{value}"
    number = _number(value)
    if number is not None:
        return f"n:{number!r}"
    if isinstance(value, str):
        truth = _bool_text(value)
        return f"b:{truth}" if truth is not None else f"s:{value}"
    return "j:" + json.dumps(value, sort_keys=True, default=str)


def _joined(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    """Two items as one: the fields and the files of both, the second's winning."""
    joined = {"json": {**first.get("json", {}), **second.get("json", {})}}
    files = {**(first.get("binary") or {}), **(second.get("binary") or {})}
    if files:
        joined["binary"] = files
    return joined


class Merge(NodeType):
    """Joins two branches (design 0.1, M15): Append (A's items, then B's), By position (the n-th of A
    with the n-th of B while both have one) or By a field (each item of A with the first of B whose
    field has the same value; an item of A without one is dropped). Require both: nothing when one
    side gave nothing. A side that was skipped gave nothing."""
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
         "label": N_("Field"), "kind": "text", "default": "", "shown_when": {"mode": ["field"]},
         "hint": N_("Its name, a dot for depth, e.g. customer.id; 42 meets \"42\" as in IF.")},
        {"name": "require_both", "label": N_("Only when both branches give items"), "kind": "switch", "default": False},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        first, second = ctx.inputs.get("a", []), ctx.inputs.get("b", [])
        if ctx.param("require_both", 0) and (not first or not second):
            return {"main": []}
        mode = ctx.param("mode", 0)
        if mode == "position":
            return {"main": [_joined(one, other) for one, other in zip(first, second, strict=False)]}
        if mode == "field":
            field = str(ctx.param("field", 0) or "").strip()
            if not field:
                raise StepFailed(NO_FIELD)
            partners: dict[str, dict[str, Any]] = {}
            for other in second:
                value = at(other.get("json", {}), field)
                if value is not _MISSING:
                    partners.setdefault(_join_key(value), other)
            joined = []
            for one in first:
                value = at(one.get("json", {}), field)
                partner = partners.get(_join_key(value)) if value is not _MISSING else None
                if partner is not None:
                    joined.append(_joined(one, partner))
            return {"main": joined}
        return {"main": [*first, *second]}


class Loop(NodeType):
    """Loop in batches (plan 20): the steps after Batch run once for each batch of the items; what comes
    back into Back is gathered, and after the last batch Done gives it (with no way back, the items as
    they came). The engine walks it (engine/walk.py, engine/loops.py); the step itself only says how."""
    type = "loop"
    label = N_("Loop in batches")
    description = N_("Runs the steps after it once for each batch of the items.")
    group = "logic"
    inputs = ("main", "back")
    input_labels = {"main": N_("Items#an input of Loop in batches"), "back": N_("Back#an input of Loop in batches")}
    outputs = ("batch", "done")
    output_labels = {"batch": N_("Batch#an output of Loop in batches"), "done": N_("Done#an output of Loop in batches")}
    settings_tab = False  # no retry or On error of its own: its steps have theirs (review of plan 20, M4)
    params = [{"name": "batch_size", "label": N_("Batch size"), "kind": "number", "default": 10, "required": True,
               "hint": N_("1 to 10 000 items in a batch.")}]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:  # the engine walks a loop itself (plan 20, Task 3)
        raise StepFailed(NOT_WALKED)


NOT_WALKED = N_("A loop runs only in a run of its workflow.")
NO_CALLS = N_("Run a sub-workflow runs only in a run on the server.")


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
        call = ctx.run.call_workflow
        if call is None:
            raise StepFailed(NO_CALLS)
        wait = ctx.param("wait", 0) not in (False, "false")
        given = call(ctx.param("workflow", 0), list(ctx.items), wait)
        return {"main": given if wait else list(ctx.items)}

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:  # Each item in a run of its own
        call = ctx.run.call_workflow
        if call is None:
            raise StepFailed(NO_CALLS)
        wait = ctx.param("wait", index) not in (False, "false")
        given = call(ctx.param("workflow", index), [item], wait)
        return {"main": given if wait else [item]}


STEPS: tuple[type[NodeType], ...] = (NoOp, StopAndError, Filter, Switch, Wait, Merge, Loop, CalledByWorkflow,
                                       RunWorkflow)
