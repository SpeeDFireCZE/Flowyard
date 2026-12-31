# SPDX-License-Identifier: AGPL-3.0-or-later
"""A form field shown by a condition on an earlier field's value (plan 44; conditions: plan 76, the owner, 11. 12.
2026): {field, operator, is}, equals when no operator is given (every form of before). The value is the text the
field gives ("on" for a ticked checkbox, "" for none), compared as text; the page does the same (static/js/form.js),
both read static/js/form_conditions.cases.json."""
from __future__ import annotations

from typing import Any

from .engine.alike import shaped

FORM_CONDITIONS = ("equals", "not_equals", "contains", "not_contains", "starts_with", "ends_with", "is_empty",
                   "is_not_empty")


def shown(condition: dict[str, Any], value: str) -> bool:
    operator, value, wanted = condition.get("operator") or "equals", shaped(value), shaped(str(condition.get("is") or ""))
    if operator in ("equals", "not_equals"):
        return (value.strip() == wanted.strip()) == (operator == "equals")
    if operator in ("contains", "not_contains"):
        return (wanted in value) == (operator == "contains")
    if operator == "starts_with":
        return value.startswith(wanted)
    if operator == "ends_with":
        return value.endswith(wanted)
    return (value.strip() == "") == (operator == "is_empty")
