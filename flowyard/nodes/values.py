# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the steps read and write the values of items, the same way in all of them (audit of 24. 12. 2026: yes and no,
numbers and names with dots were read in four): a field by its name, a value as a number, as a text and as a key, which
of two comes first, and when two are the same."""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

from ..engine import StepFailed
from ..i18n_keys import N_

BAD_FIELD_NAME = N_("A field needs a name; “{name}” is none.")
MISSING = object()  # what a field that is not there holds
MOST_DOTS = 200  # in a name that is more than one key: data is at most 64 levels deep, and each dot is tried
WHOLE = re.compile(r"[+-]?[0-9]{1,4300}")  # as many digits as Python reads
# Read in one way only: a field of a webhook with a hundred thousand digits and a letter kept the whole server for minutes
DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,4})?")
# As people write them: decimals after a comma or a dot, and between the thousands a space, or the other of the two
BY_HAND = re.compile(r"""[+-]?(?:
    (?:[0-9]+|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+)(?:[.,][0-9]+)?  # 12,50 or 1 250.50
    |[1-9][0-9]{0,2}(?:,[0-9]{3})+\.[0-9]+  # 1,250.50
    |[1-9][0-9]{0,2}(?:\.[0-9]{3})+,[0-9]+  # 1.250,50
    |[1-9][0-9]{0,2}(?:,[0-9]{3}){2,}  # 1,250,000
    )""", re.VERBOSE)
UNSURE = re.compile(r"[+-]?[1-9][0-9]{0,2}[.,][0-9]{3}")  # 1,250: more than a thousand to some, more than one to others
MILLIONS = re.compile(r"[+-]?[1-9][0-9]{0,2}(?:\.[0-9]{3}){2,}")  # 1.250.000; it may be a version too


# --- fields -----------------------------------------------------------------------------------------------------------

def _place(data: Any, name: str) -> tuple[dict[str, Any], str] | None:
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
        if name[:end] in data and (found := _place(data[name[:end]], name[end + 1:])):
            return found
        end = name.rfind(".", 0, end)
    return None


def at(data: Any, name: str) -> Any:
    """The value of the field a name means, or MISSING."""
    place = _place(data, name)
    return place[0][place[1]] if place else MISSING


def take(data: dict[str, Any], name: str) -> Any:
    """at(), the field taken out of its object."""
    place = _place(data, name)
    return place[0].pop(place[1]) if place else MISSING


def last_key(data: Any, name: str) -> str:
    """The key of the field itself, without the way to it."""
    place = _place(data, name)
    return place[1] if place else name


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

def number(value: Any) -> int | float | None:
    """The number a value is, or writes as a text. A whole one keeps every digit: order numbers, SIM cards and ids of 17
    digits and more were the same one as a floating-point number, and Merge gave a person another's data. None for
    anything else: yes and no, "1_0", "nan", digits of other scripts."""
    if isinstance(value, str):
        written = value.strip()
        value = int(written) if WHOLE.fullmatch(written) else float(written) if DECIMAL.fullmatch(written) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if isinstance(value, int) or math.isfinite(value) else None


Reader = Callable[[Any], int | float | None]


def _by_hand(written: str) -> tuple[int | float | None, str | None]:
    """(the number a person wrote so, the sign that surely stands before decimals in it); None for what is none, or may be
    read in two ways."""
    found = number(written)
    if found is not None:
        return found, "." if "." in written else None
    if not BY_HAND.fullmatch(written):
        return None, None
    written = re.sub(r"\s", "", written)
    # the sign between the thousands is there more than once, or before the other
    thousands = "," if written.count(",") > 1 or written.rfind(",") < written.rfind(".") else "."
    decimals = "," if thousands == "." and "," in written else "." if "," in written or "." in written else None
    return number(written.replace(thousands, "").replace(",", ".")), decimals


def amounts(column: Iterable[Any]) -> Reader:
    """What reads the numbers of one column of data: as number() has them, or as people write them into a sheet, "12,50",
    "1 250,50", "1.250,50", "1,250.50". What a sign means is seen in the whole column: beside "980,00" a "1.250" is more than
    a thousand, and beside "12.50" a "1,250" is. Where nothing shows it, "1.250" is what a machine writes, one and a quarter,
    and "1,250" is no number; where both signs stand before decimals, neither is. A parameter, a time and what is a key or an
    id are read by number() alone."""
    known = {one: _by_hand(one) for one in {value.strip() for value in column if isinstance(value, str)}}
    signs = {sign for one, (_number, sign) in known.items() if sign and not UNSURE.fullmatch(one)}

    def read(value: Any) -> int | float | None:
        if not isinstance(value, str):
            return number(value)
        one = value.strip()
        if UNSURE.fullmatch(one):
            sign = "," if "," in one else "."
            if signs == {sign} or (not signs and sign == "."):
                return number(one.replace(",", "."))
            return number(one.replace(sign, "")) if signs and sign not in signs else None
        if signs == {","} and MILLIONS.fullmatch(one):
            return number(one.replace(".", ""))
        return known[one][0] if one in known else _by_hand(one)[0]

    return read


def amount(value: Any) -> int | float | None:
    """The number of a value that stands alone."""
    return amounts([value])(value)


def text(value: Any) -> str:
    """A value as a text holds it: nothing for null, yes and no as true and false, a list or an object as JSON."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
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


def written(value: Any) -> str:
    """The value as JSON, its fields in order: the same for the same data only."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def join_key(value: Any) -> tuple[str, Any]:
    """What pairs an item with another by a field (Merge, Compare): 42 meets "42" and yes meets "true"; two texts meet
    when they are the same, so "007" is not "7" nor "12E3" 12000."""
    if truth(value) is not None:
        return "yes or no", truth(value)
    found = number(value)
    if found is not None and (not isinstance(value, str) or str(found) == value.strip()):
        return "number", found
    return ("text", value) if isinstance(value, str) else ("data", written(value))


def order(value: Any, read: Reader = amount) -> tuple[int, Any]:
    """The place of a value among others: numbers, as `read` has those of its column, then texts by their letters, then the
    rest as JSON."""
    found = read(value)
    if found is not None:
        return 0, found
    return (1, value.casefold()) if isinstance(value, str) else (2, written(value))
