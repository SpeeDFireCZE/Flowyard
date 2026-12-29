# SPDX-License-Identifier: AGPL-3.0-or-later
"""The field of an object that a name means, for the steps (nodes/values.py) and for expressions (changes.py)."""
from __future__ import annotations

from typing import Any

MISSING = object()  # what a field that is not there holds
MOST_DOTS = 200  # in a name that is more than one key: data is at most 64 levels deep, and each dot is tried


def place(data: Any, name: str) -> tuple[dict[str, Any], str] | None:
    """(the object, its key) that a name means: a dot for depth, "customer.email". A key may hold dots of its own (a CSV's
    "unit.price", Summarize's "sum_body.amount"), so at each object the longest beginning of the name that is a key there
    goes first: such a field was no field at all, and no step said so."""
    if not isinstance(data, dict):
        return None
    if name in data:
        return data, name
    if name.count(".") > MOST_DOTS:
        return None
    end = name.rfind(".")
    while end > 0:
        if name[:end] in data and (found := place(data[name[:end]], name[end + 1:])):
            return found
        end = name.rfind(".", 0, end)
    return None


def at(data: Any, name: str) -> Any:
    """The value of the field a name means, or MISSING."""
    found = place(data, name)
    return found[0][found[1]] if found else MISSING
