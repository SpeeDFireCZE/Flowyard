# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the steps read and write the values of items, the same way in all of them (audit of 24. 12. 2026: yes and no,
numbers and names with dots were read in four): a field by its name, a value as a text, and when two are the same. What the
expressions have too is in the engine: a value as a number (numbers.py) and as a key, and which of two comes first (order.py)."""
from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from typing import Any

from ..engine import StepFailed
from ..engine.alike import is_blank, look_alike, truth
from ..engine.fields import MISSING, MOST_DOTS, in_two, place
from ..engine.numbers import amount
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
    no object too. To the letter: beside a sheet's "Email " an "Email" is another field, as whoever cleans it wants it. A name of
    more dots than data are ever deep is the name of one field."""
    while name not in data:
        if not all(part.strip() for part in name.split(".")):
            raise StepFailed(BAD_FIELD_NAME, name=name)
        if "." not in name or name.count(".") > MOST_DOTS:
            break
        ways = ((data.get(beginning), rest) for beginning, rest in in_two(name))
        within, rest = next((way for way in ways if isinstance(way[0], dict)), (None, ""))
        if within is None:  # nothing of it is there
            first, _dot, rest = name.partition(".")
            within = data[first] = {}
        data, name = within, rest
    data[name] = value


# one of a list, in quotes or as it stands, up to its comma; each letter is read once, whatever quotes there are
ONE_NAME = re.compile(r'\s*+(?:"((?:[^"]++|"")*+)"\s*+(?=,|\Z)|([^,]*+))(?:,|\Z)')


def names(given: Any) -> list[str]:
    """The names of fields written as a list separated by commas, each once; one with a comma in it stands in quotes, as in a
    CSV: id, "Price, CZK" (plan 95). The window writes them so (settings/inputFields.js)."""
    found = (quoted.replace('""', '"') or plain for quoted, plain in ONE_NAME.findall(str(given or "")))
    return list(dict.fromkeys(name.strip() for name in found if name.strip()))


def _in_a_list(name: str) -> str:
    """The name as it stands in such a list: in quotes when it has a comma, or begins as one in quotes does. An expression that gives some is none."""
    return '"{}"'.format(name.replace('"', '""')) if "{{" not in name and ("," in name or name.startswith('"')) else name


def written_names(given: Iterable[str]) -> str:
    """The list that names() reads."""
    return ", ".join(dict.fromkeys(_in_a_list(name.strip()) for name in given))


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


def as_dict(value: Any) -> dict[str, Any]:
    """An object where one should be in what somebody else sent; an empty one for anything else."""
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def nothing(value: Any) -> bool:
    """No value: a field that is not there, null, or a text with nothing to see."""
    return value is MISSING or value is None or is_blank(value)


def is_empty(value: Any) -> bool:
    """As nothing() has it, or a list or an object with nothing in it."""
    return nothing(value) or (isinstance(value, (list, dict)) and not value)


def same(left: Any, right: Any) -> bool:
    """Equal as "equals" has it: a number and a text that writes it (5 and "5"), yes and "true" but never 1, two texts
    when they look the same (engine/alike.py), lists and objects value by value."""
    if isinstance(left, bool) or isinstance(right, bool):
        return truth(left) is not None and truth(left) == truth(right)
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(same(left[name], right[name]) for name in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(same, left, right))
    if isinstance(left, (int, float)) or isinstance(right, (int, float)):
        return amount(left) is not None and amount(left) == amount(right)
    if isinstance(left, str) and isinstance(right, str):
        return left == right or look_alike(left, right)
    return left == right
