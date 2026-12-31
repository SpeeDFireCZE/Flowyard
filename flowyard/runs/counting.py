# SPDX-License-Identifier: AGPL-3.0-or-later
"""How many items of a step's input meet its conditions, or go to each output of Switch (plan 93): worked out as a run does it, item by
item, for the preview (preview.py), whose input this is."""
from __future__ import annotations

import collections
import dataclasses
import time
from collections.abc import Callable, Sequence
from typing import Any

from jinja2.sandbox import SecurityError

from ..engine import StepFailed, links
from ..engine.expressions import ExpressionError, default_engine
from ..engine.limits import evaluation_budget
from ..nodes.conditions import by_group, compare, joined
from ..nodes.flow import Switch

# Seconds of the processor, and twice as many by the clock: every match of a regular expression lets the other threads go on, and waits for
# its turn again. Of more items than that gets to, the first ones are counted
COUNTING = 0.5
REFUSED = (ExpressionError, StepFailed, SecurityError, RecursionError, ValueError)  # the last three of a comparison, no engine is around it
NOWHERE = ""  # the output of an item Switch lets go
UNTOLD = object()  # of an item: what is asked reads more than the records say (links.UNTOLD, Input.tells)


@dataclasses.dataclass(frozen=True)
class Input:
    """What the step gets: its items as far as the records kept them, how many there were, what an expression reads for one of them, and
    whether the records have what some values read beside the item itself, as a run has it for each of the items."""

    items: Sequence[Any]
    total: int
    context: Callable[[int], dict[str, Any]]
    tells: Callable[..., bool] = lambda *_values: True


def met(given: Input, rows: list[dict[str, Any]], combine: str) -> tuple[list[dict[str, int | None]], dict[str, Any] | None]:
    """([{"met": how many items meet the condition, "failed": for how many nobody can tell}], {"of": how many were worked out, "all": how many
    the step had, and the same of all the conditions as `combine` has it}); None for what the records do not tell, nothing counted at all,
    nor of a single item: that is shown whole."""
    told = [given.tells(row["left"], row["right"]) for row in rows]
    found = []
    if len(given.items) > 1:
        found = _each(given, lambda context: [_holds(row, context) if one else UNTOLD for row, one in zip(rows, told, strict=True)])
    each = [_met(column) for column in zip(*found, strict=True)] or [_met([UNTOLD])] * len(rows)
    # a condition that fails for an item fails the step there, whatever the others say
    whole = [UNTOLD if UNTOLD in holds else together(rows, holds, combine)["holds"] for holds in found]
    return each, {"of": len(found), "all": given.total, **_met(whole)} if found else None


def _met(said: Sequence[Any]) -> dict[str, int | None]:
    return {"met": None, "failed": None} if UNTOLD in said else {"met": said.count(True), "failed": said.count(None)}


def together(rows: list[dict[str, Any]], holds: Sequence[bool | None], combine: str) -> dict[str, Any]:
    """{"holds": whether the conditions hold together, "groups": {group: whether it does}}, `holds` being whether each does; None where one
    of them cannot be told."""
    unknown = {row["group"] for row, one in zip(rows, holds, strict=True) if one is None}
    groups = by_group(rows, [bool(one) for one in holds], combine)
    return {"holds": None if unknown else joined(groups, combine),
            "groups": {str(group): None if group in unknown else one for group, one in groups.items()}}


def routed(given: Input, switch: dict[str, Any]) -> tuple[dict[str, int], dict[str, Any] | None]:
    """({output: how many items Switch sends there}, how many were counted, as met() has it). `switch`: its parameters."""
    told = given.tells(switch["value"], *(case["value"] for case in switch["cases"]))
    found = _each(given, lambda context: _way(switch, context)) if told else []
    if not found or UNTOLD in found:
        return {}, None
    return dict(collections.Counter(one for one in found if one)), {"of": len(found), "all": given.total, "met": None, "failed": found.count(None)}


def _each(given: Input, asked: Callable[[dict[str, Any]], Any]) -> list[Any]:
    """What `asked` says of the items, one after another, as far as COUNTING seconds get; not of the one they ended at: what was said of it
    may be of the time."""
    end, late, found = time.thread_time() + COUNTING, time.monotonic() + 2 * COUNTING, []
    for index in range(len(given.items)):
        with evaluation_budget(end - time.thread_time()) as left:
            said = asked(given.context(index))
        if time.thread_time() > end or left.patterns <= 0:
            break
        found.append(said)
        if time.monotonic() > late:
            break
    return found


def _answer(work: Callable[[], Any]) -> Any:
    """What `work` gives for an item; None where it fails, UNTOLD where the records do not say what it reads."""
    try:
        return work()
    except links.Untold:
        return UNTOLD
    except REFUSED:
        return None


def _holds(row: dict[str, Any], context: dict[str, Any]) -> Any:
    return _answer(lambda: compare(row["operator"], *(default_engine.evaluate(row[side], context) for side in ("left", "right"))))


@dataclasses.dataclass(frozen=True)
class _Asked:
    """All that a step which only sorts its items asks of its context: its parameters, worked out for the item."""

    params: dict[str, Any]
    context: dict[str, Any]

    def param(self, name: str, _index: int = 0) -> Any:
        return default_engine.evaluate(self.params.get(name), self.context)


def _way(switch: dict[str, Any], context: dict[str, Any]) -> Any:
    """The output Switch sends the item to, or NOWHERE."""
    return _answer(lambda: next(iter(Switch.run_item(_Asked(switch, context), 0, {})), NOWHERE))
