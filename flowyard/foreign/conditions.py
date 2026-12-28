# SPDX-License-Identifier: AGPL-3.0-or-later
"""The conditions of n8n's IF, Filter and Switch (plan 79) as Flowyard's: an operation with an operator here by it, one without
by an expression that asks the same. The format is the export's; nothing of n8n's code or texts."""
from __future__ import annotations

import json
from typing import Any

from ..i18n_keys import N_
from ..nodes.conditions import UNARY
from ..nodes.values import as_dict, as_list
from . import patterns
from .expressions import by_expression
from .made import Said

CHANGED = N_("From n8n: the condition {operation} has no counterpart here and became {operator}: check it.")

OPERATORS = {"equals": "equals", "equal": "equals", "notEquals": "not_equals", "notEqual": "not_equals",
             "contains": "contains", "notContains": "not_contains", "startsWith": "starts_with", "notStartsWith": "not_starts_with",
             "endsWith": "ends_with", "notEndsWith": "not_ends_with", "gt": "greater", "larger": "greater", "lt": "less", "smaller": "less",
             "gte": "at_least", "largerEqual": "at_least", "lte": "at_most", "smallerEqual": "at_most",
             "empty": "is_empty", "isEmpty": "is_empty", "notEmpty": "is_not_empty", "isNotEmpty": "is_not_empty",
             "regex": "matches", "notRegex": "not_matches", "true": "equals", "false": "equals"}
NEAR = {"after": "greater", "before": "less", "afterOrEquals": "at_least", "beforeOrEquals": "at_most", "exists": "is_not_empty",
        "notExists": "is_empty"}
# what no operator here asks, as an expression of JavaScript that gives yes or no
ASKED = {"exists": "({left}) != null", "notExists": "({left}) == null",
         **{f"length{name}": f"({{left}}).length {sign} ({{right}})" for name, sign in (("Equals", "=="), ("NotEquals", "!="), ("Gt", ">"),
                                                                                       ("Lt", "<"), ("Gte", ">="), ("Lte", "<="))}}
OF_TEXTS = ("equals", "not_equals", "contains", "not_contains", "starts_with", "not_starts_with", "ends_with", "not_ends_with")
OPTIONS = ("ignoreCase", "looseTypeValidation")  # the second: here a number and its text are always the same
# of the first version, by the kind of a condition: its operation and its value where the file leaves them out
LEFT_OUT = {"string": ("equal", ""), "number": ("smaller", 0), "boolean": ("equal", False), "dateTime": ("after", "")}


def _script(value: Any) -> str | None:
    """A value as JavaScript: what stands in its {{ }}, or a constant; None for a text put together of several."""
    if not by_expression(value):
        return json.dumps(value)
    text = value[1:]
    if "{{" not in text:
        return json.dumps(text)
    source = text.strip()
    return source[2:-2] if source.startswith("{{") and source.find("}}") == len(source) - 2 else None


def _in_small_letters(value: Any) -> Any:
    if isinstance(value, str) and not by_expression(value):
        return value.lower()
    script = _script(value)
    return value if script is None else f"={{{{ String({script}).toLowerCase() }}}}"


def condition(one: dict[str, Any], operation: Any, right: Any, said: Said, name: str, *, any_case: bool = False, of_one_value: bool = False) -> dict[str, str]:
    """`one`: the condition, its left value under either name; `of_one_value`: of a Switch, all of whose cases ask the same value."""
    left = one.get("leftValue", one.get("value1"))
    scripts = _script(left), _script(right)
    if operation in ASKED and not of_one_value and None not in scripts:
        return {"left": said.text(f"={{{{ {ASKED[operation].format(left=scripts[0], right=scripts[1])} }}}}", name), "operator": "equals", "right": "true"}
    operator = OPERATORS.get(operation)
    if operator is None:
        operator = NEAR.get(operation, "equals")
        said.say(CHANGED, operation=str(operation), operator=operator)
    if operator in ("matches", "not_matches"):
        right = patterns.as_here(said.text(right, name), said, any_case=any_case)
    elif operation in ("true", "false"):
        right = operation
    else:
        if any_case and operator in OF_TEXTS:
            left, right = _in_small_letters(left), _in_small_letters(right)
        right = said.text(right, name)
        if not right and operator in ("equals", "not_equals"):  # a case of Switch without a text is none here
            operator = {"equals": "is_empty", "not_equals": "is_not_empty"}[operator]
    return {"left": said.text(left, name), "operator": operator, "right": "" if operator in UNARY else right}


def newer(given: dict[str, Any], options: dict[str, Any], said: Said, name: str, *, of_one_value: bool = False) -> list[dict[str, str]]:
    """The conditions of a node, or of a rule of Switch, as they are written since the second version."""
    any_case = as_dict(given.get("options")).get("caseSensitive", options.get("ignoreCase") is not True) is False
    return [condition(one, as_dict(one.get("operator")).get("operation"), one.get("rightValue"), said, name, any_case=any_case, of_one_value=of_one_value)
            for one in as_list(given.get("conditions")) if isinstance(one, dict)]


def conditions(p: dict[str, Any], version: float, said: Said) -> tuple[list[dict[str, str]], str]:
    """(the rows of IF or Filter, how they are combined)."""
    if version >= 2:
        found, options = as_dict(p.get("conditions")), as_dict(p.get("options"))
        said.rest(options, OPTIONS, "options.")
        return newer(found, options, said, "conditions"), "any" if found.get("combinator") == "or" else "all"
    rows = [condition(one, one.get("operation", operation), one.get("value2", value), said, "conditions")
            for kind, (operation, value) in LEFT_OUT.items()
            for one in as_list(as_dict(p.get("conditions")).get(kind)) if isinstance(one, dict)]
    return rows, "any" if p.get("combineOperation") == "any" or p.get("combineConditions") == "OR" else "all"
