# SPDX-License-Identifier: AGPL-3.0-or-later
"""The field of an object that a name means, for the steps (nodes/values.py) and for expressions (changes.py)."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from typing import Any

MISSING = object()  # what a field that is not there holds
MOST_DOTS = 200  # in a name that is more than one key: data is at most 64 levels deep, and each dot is tried


def place(data: Any, name: str) -> tuple[dict[str, Any], str] | None:
    """(the object, its key) that a name means: a dot for depth, "customer.email". A key may hold dots of its own (a CSV's
    "unit.price", Summarize's "sum_body.amount"), so at each object the longest beginning of the name that is a key there
    goes first: such a field was no field at all, and no step said so. Where there is none, a key that is the same but for the
    blanks around it is meant: a sheet's "Name " was offered, and then not found (plan 95)."""
    return (_exact(data, name) or _but_for_blanks(data, name)) if data else None


def in_two(name: str) -> Iterator[tuple[str, str]]:
    """The name parted at each of its dots, the longest beginning first."""
    end = name.rfind(".")
    while end > 0:
        yield name[:end], name[end + 1:]
        end = name.rfind(".", 0, end)


def _exact(data: Any, name: str) -> tuple[dict[str, Any], str] | None:
    if not isinstance(data, dict):
        return None
    if name in data:
        return data, name
    if name.count(".") > MOST_DOTS:
        return None
    for beginning, rest in in_two(name):
        if beginning in data and (found := _exact(data[beginning], rest)):
            return found
    return None


def is_there(data: Any, name: str) -> bool:
    """Whether there is a field of the name to the letter."""
    return _exact(data, name) is not None


def _bare(key: str) -> str:
    return key.replace("\ufeff", "").strip()  # the first name of a file in UTF-8 may have that sign before it


def _but_for_blanks(data: Any, name: str) -> tuple[dict[str, Any], str] | None:
    if not isinstance(data, dict) or name.count(".") > MOST_DOTS:
        return None
    if name in data:
        return data, name
    there = [key for key in data if isinstance(key, str)]
    if "." not in name and name == name.strip() and [*map(str.strip, there)] == there and "\ufeff" not in "".join(there):
        return None  # most often: a field that is not there, looked for in every item
    keys = defaultdict(list)
    for key in there:
        keys[_bare(key)].append(key)
    if (whole := _bare(name)) in keys:
        return data, keys[whole][0]
    for beginning, rest in in_two(name):
        for key in keys.get(_bare(beginning), ()):
            if found := _but_for_blanks(data[key], rest):
                return found
    return None


def at(data: Any, name: str) -> Any:
    """The value of the field a name means, or MISSING."""
    found = place(data, name)
    return found[0][found[1]] if found else MISSING
