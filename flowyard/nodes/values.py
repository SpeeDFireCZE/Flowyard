# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the steps read and write the values of items, the same way in all of them (audit of 24. 12. 2026: yes and no,
numbers and names with dots were read in four): a field by its name, a value as a number, as a text and as a key, which
of two comes first, and when two are the same."""
from __future__ import annotations

import json
from collections import Counter
from typing import Any

from ..engine import StepFailed
from ..engine.fields import MISSING, place
from ..engine.numbers import amount, number
from ..engine.order import written
from ..engine.plain import written_number
from ..i18n_keys import N_

BAD_FIELD_NAME = N_("A field needs a name; “{name}” is none.")


# --- fields -----------------------------------------------------------------------------------------------------------

def take(data: dict[str, Any], name: str) -> Any:
    """at(), the field taken out of its object."""
    found = place(data, name)
    return found[0].pop(found[1]) if found else MISSING


def last_key(data: Any, name: str) -> str:
    """The key of the field itself, without the way to it."""
    found = place(data, name)
    return found[1] if found else name


def put(data: dict[str, Any], name: str, value: Any) -> None:
    """The field a name means made `value`; the objects on the way that are not there are made, in the place of what is
    no object too."""
    while name not in data:
        if not all(part.strip() for part in name.split(".")):
            raise StepFailed(BAD_FIELD_NAME, name=name)
        end = name.rfind(".")
        while end > 0 and not isinstance(data.get(name[:end]), dict):
            end = name.rfind(".", 0, end)
        if end < 0:  # nothing of it is there
            end = name.find(".")
            if end < 0:
                break
            data[name[:end]] = {}
        data, name = data[name[:end]], name[end + 1:]
    data[name] = value


def names(given: Any) -> list[str]:
    """The names of fields written as a list separated by commas, each once."""
    return list(dict.fromkeys(name.strip() for name in str(given or "").split(",") if name.strip()))


class Columns:
    """The names of the columns of a CSV or of a query, each one's own: of several with one name the last keeps it, as it
    always had it, and those before it, whose values were lost, are phone_1, phone_2 (audit of 24. 12. 2026). One without a
    name is column3."""

    def __init__(self, header: list[str]) -> None:
        named = [name or f"column{place}" for place, name in enumerate(header, 1)]
        self._used, self._last = set(named), Counter()  # the last number a name was given with
        left = Counter(named)
        self.names: list[str] = []
        for name in named:
            left[name] -= 1
            self.names.append(self._own(name) if left[name] else name)
        self.given = len(self.names)

    def _own(self, name: str) -> str:
        while True:
            self._last[name] += 1
            own = f"{name}_{self._last[name]}"
            if own not in self._used:
                self._used.add(own)
                return own

    def at_least(self, count: int) -> list[str]:
        """The names, and names for the columns up to `count` that have none."""
        while len(self.names) < count:
            name = f"column{len(self.names) + 1}"
            self.names.append(self._own(name) if name in self._used else name)
            self._used.add(name)
        return self.names


def pairs(rows: Any) -> list[tuple[str, str]]:
    """Name/value rows as pairs of texts; rows without a name are left out."""
    return [(str(row["name"]).strip(), text(row.get("value"))) for row in rows or []
            if isinstance(row, dict) and str(row.get("name") or "").strip()]


# --- values -----------------------------------------------------------------------------------------------------------

def text(value: Any) -> str:
    """A value as a text holds it: nothing for null, yes and no as true and false, a list or an object as JSON, 10 for 10.0."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, float):
        return written_number(value)
    return "" if value is None else str(value)


def truth(value: Any) -> bool | None:
    """Yes or no, or the text of either; None for anything else."""
    if isinstance(value, str):
        return {"true": True, "false": False}.get(value.strip().lower())
    return value if isinstance(value, bool) else None


def as_dict(value: Any) -> dict[str, Any]:
    """An object where one should be in what somebody else sent; an empty one for anything else."""
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def nothing(value: Any) -> bool:
    """No value: a field that is not there, null or an empty text."""
    return value is MISSING or value is None or value == ""


def is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, dict)) and not value)


def same(left: Any, right: Any) -> bool:
    """Equal as "equals" has it: a number and a text that writes it (5 and "5"), yes and "true" but never 1, two texts
    only when they are one text, lists and objects value by value."""
    if isinstance(left, bool) or isinstance(right, bool):
        return truth(left) is not None and truth(left) == truth(right)
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(same(left[name], right[name]) for name in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(same, left, right))
    if isinstance(left, (int, float)) or isinstance(right, (int, float)):
        return amount(left) is not None and amount(left) == amount(right)
    return left == right


def join_key(value: Any) -> tuple[str, Any]:
    """What pairs an item with another by a field (Merge, Compare): 42 meets "42" and yes meets "true"; two texts meet
    when they are the same, so "007" is not "7" nor "12E3" 12000."""
    if truth(value) is not None:
        return "yes or no", truth(value)
    found = number(value)
    if found is not None and (not isinstance(value, str) or str(found) == value.strip()):
        return "number", found
    return ("text", value) if isinstance(value, str) else ("data", written(value))
