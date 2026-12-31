# SPDX-License-Identifier: AGPL-3.0-or-later
"""The conditions of IF, Filter, Switch and the triggers' Only when (plan 76: does not contain, starts with, ends with
and is not empty), in the order the step's window offers them."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ..engine import StepFailed, patterns
from ..engine.alike import as_seen, shaped
from ..engine.numbers import UNSURE, amounts
from ..i18n_keys import N_
from .values import is_empty, same, text

OPERATORS = ["equals", "not_equals", "contains", "not_contains", "starts_with", "not_starts_with", "ends_with", "not_ends_with",
             "greater", "at_least", "less", "at_most", "is_empty", "is_not_empty", "matches", "not_matches"]
OPERATOR_LABELS = {"equals": N_("equals"), "not_equals": N_("does not equal"), "contains": N_("contains"),
                   "not_contains": N_("does not contain"), "starts_with": N_("starts with"),
                   "not_starts_with": N_("does not start with"), "ends_with": N_("ends with"),
                   "not_ends_with": N_("does not end with"), "is_not_empty": N_("is not empty"),
                   "matches": N_("matches the regular expression"),
                   "not_matches": N_("does not match the regular expression"),
                   "greater": N_("is greater than"), "at_least": N_("is at least"), "less": N_("is less than"),
                   "at_most": N_("is at most"), "is_empty": N_("is empty")}
UNARY = ("is_empty", "is_not_empty")  # conditions that need no value (plan 76)
PARTS = ("contains", "starts_with", "ends_with")  # those that look for a text in another
# those that a blank alone may be looked for by
SEEKING = (*PARTS, "not_contains", "not_starts_with", "not_ends_with", "matches", "not_matches")
OPPOSITES = {"not_equals": "equals", "is_not_empty": "is_empty", "not_contains": "contains", "not_matches": "matches",
             "not_starts_with": "starts_with", "not_ends_with": "ends_with", "at_least": "less", "at_most": "greater"}
CANNOT_COMPARE = N_("“{left}” and “{right}” cannot be compared with “{operator_label}”.")
# The parameters of a step that asks conditions (IF, Filter), and the column of rows that hold one each (Switch, Only when)
CONDITIONS = {"name": "conditions", "label": N_("Conditions"), "kind": "conditions", "default": [], "choices": OPERATORS,
              "choice_labels": OPERATOR_LABELS}
COMBINE = {"name": "combine", "label": N_("Combine"), "kind": "choice", "choices": ["all", "any"], "joins": "conditions",
           "choice_labels": {"all": N_("All conditions"), "any": N_("Any condition")}, "default": "all"}
OPERATOR = {"name": "operator", "label": N_("Condition"), "kind": "choice", "choices": OPERATORS,
            "choice_labels": OPERATOR_LABELS}


def compare(operator: str, left: Any, right: Any, asked: str = "") -> bool:
    """One condition; StepFailed for values that cannot be ordered (it names the operator `asked`) and a pattern that fails."""
    if operator in OPPOSITES:
        return not compare(OPPOSITES[operator], left, right, operator)
    if operator == "equals":
        return same(left, right)
    if operator == "is_empty":
        return is_empty(left)
    if operator == "matches":  # the right side is the pattern (engine/patterns.py; plan 18)
        try:
            return patterns.test(left, right)
        except patterns.PatternFailed as failed:
            raise StepFailed(failed.message, **failed.values) from None
    if operator in PARTS:
        if operator == "contains" and isinstance(left, list):
            return any(same(one, right) for one in left)
        return left is not None and _has(operator, left, right)  # nothing starts with or contains anything
    read = amounts((left, right))
    first, second = read(left), read(right)
    if first is None or second is None:
        by_letters = isinstance(left, str) and isinstance(right, str)
        if by_letters and first is not second:  # one is a number: "1,250" may be more than 900 or less
            by_letters = not any(UNSURE.fullmatch(one.strip()) for one in (left, right))
        if not by_letters:
            raise StepFailed(CANNOT_COMPARE, left=text(left), right=text(right), operator_label=OPERATOR_LABELS[asked or operator])
        first, second = as_seen(left), as_seen(right)
    return first > second if operator == "greater" else first < second


def _has(operator: str, left: Any, right: Any) -> bool:
    """Whether a text starts with, ends with or contains another, or an object has a field of such a name. The blanks around the first
    are not seen; one of the other may be meant ("No " is not the beginning of "Nobody"), the end of a line came with the value of a step."""
    if isinstance(left, dict) and operator == "contains":
        return as_seen(text(right)) in map(as_seen, left)
    whole, part = shaped(text(left)), shaped(text(right))
    part = part.strip("\n") or part
    if operator == "contains":
        return part in whole
    if not part.strip():  # a blank is looked for
        return whole.startswith(part) if operator == "starts_with" else whole.endswith(part)
    return whole.lstrip().startswith(part.lstrip()) if operator == "starts_with" else whole.rstrip().endswith(part.rstrip())


def by_group(rows: Sequence[dict[str, Any]], found: Iterable[bool], combine: Any) -> dict[int, bool]:
    """{group: whether it holds}, `found` being whether each of the rows does: all of a group, or any of it with `combine` "any" (plan 94).
    A row that says no group is of the first."""
    groups: dict[int, list[bool]] = {}
    for row, one in zip(rows, found, strict=True):
        groups.setdefault(row.get("group") or 1, []).append(one)
    return {group: any(some) if combine == "any" else all(some) for group, some in groups.items()}


def joined(groups: Mapping[int, bool], combine: Any) -> bool:
    """Whether the groups hold together, the other way round than what is in them: (a and b) or c, (a or b) and c."""
    return all(groups.values()) if combine == "any" else any(groups.values())


def hold(rows: Any, combine: Any) -> bool:
    """Whether the conditions {left, operator, right, group?} hold; none at all do unless any of them had to."""
    rows = [row for row in rows or [] if isinstance(row, dict)]
    found = [compare(row.get("operator") or "equals", row.get("left"), row.get("right")) for row in rows]
    return joined(by_group(rows, found, combine), combine) if rows else combine != "any"
