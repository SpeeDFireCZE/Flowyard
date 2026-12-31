# SPDX-License-Identifier: AGPL-3.0-or-later
"""The changes a value goes through, one filter for each: what the window of a value writes (frontend/src/build; plan 91), for hands too:
{{ json.url | split("/") | last }}. They take a number written in a text for one, as people write it, give nothing for nothing (but
a number is never made of it), and say in words what they cannot do. What they make is counted as any filter's (filters.making)."""
from __future__ import annotations

import operator
import re
from collections.abc import Callable, Mapping
from datetime import date as Date
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from sys import getsizeof
from typing import Any

from jinja2 import Undefined
from jinja2.sandbox import SecurityError

from ..i18n_keys import N_
from ..masking import begun
from . import StepFailed, dates, fields, patterns
from .alike import is_blank
from .explained import EMPTY, NO_LIST, NOT_A_NUMBER, SHOWN, Explained, NotThere, of_nothing
from .filters import MAX_DECIMALS, MAX_DIGITS, ON_A_BILL, check_width, concat, few, making, pieces
from .limits import NEW, charge, estimated_size
from .numbers import amount as amount_of
from .numbers import amounts
from .order import join_key, order
from .plain import is_nothing, written

MOST_PATTERN = 1000  # characters of a date's pattern
LARGEST = 10**MAX_DIGITS  # the first whole number Python writes into no text
BY_ZERO = N_("Cannot divide by zero.")
NO_TEXT = N_("A text is needed here, not a list or an object.")
NO_PARTS = N_("Only a list, a text and an object have parts.")
NO_FIELDS = N_("Only an object has fields: parse the JSON of a text first, pick an element of a list.")
TOO_LARGE = N_("The number is too large.")
LONG_PATTERN = N_("A date's pattern has at most {count} characters.")
NO_SIGN = N_("Enter what to split the text by.")
ONE_SIGN = N_("Pad with a single character.")
WAYS = {"": ROUND_HALF_UP, "up": ROUND_CEILING, "down": ROUND_FLOOR}
_APART = r"""\s@<>()\[\]"',;:"""  # what stands in no e-mail address
_BLANK = r" \u00a0\u202f"
# A number as people write it: 1 250,50; 1.250,50; 1,250.50; 1'250.50; 1,250,000; 1.250.000; 12.5
_NUMBERS = (rf"[0-9]{{1,3}}(?:[{_BLANK}.][0-9]{{3}})+,[0-9]+", rf"[0-9]{{1,3}}(?:[{_BLANK},][0-9]{{3}})+\.[0-9]+", r"[0-9]{1,3}(?:['’][0-9]{3})+(?:[.,][0-9]+)?",
            r"[0-9]{1,3}(?:,[0-9]{3}){2,}", r"[0-9]{1,3}(?:\.[0-9]{3}){2,}", rf"[0-9]{{1,3}}(?:[{_BLANK}][0-9]{{3}})+", r"[0-9]+(?:[.,][0-9]+)?")
_APOSTROPHE = re.compile(r"(?<=[0-9])['’](?=[0-9]{3}(?![0-9]))")  # between thousands
# What `extract` finds by a name instead of a pattern
FOUND = {
    "number": rf"(?:(?<!\w)[+\-−])?(?:{'|'.join(_NUMBERS)})(?![0-9])",  # a sign counts only where no letter stands before it
    "email": rf"(?<![^{_APART}])[^{_APART}]+@[^{_APART}]+\.[^{_APART}.]+",
    "url": r"""https?://[^\s<>"']*[^\s<>"'.,;:!?)\]]""",
}


def _text(value: Any) -> str:
    if isinstance(value, (list, tuple, Mapping)):
        raise Explained(NO_TEXT)
    return written(value)


def split(value: Any, by: Any = ",") -> Any:
    """The pieces of a text, a list."""
    if is_nothing(value):
        return NotThere()
    text, by = _text(value), written(by)
    if not by:
        raise Explained(NO_SIGN)
    if by == "\n":  # as Windows ends a line too
        text = text.replace("\r\n", "\n")
    charge(NEW * pieces(text, by) + getsizeof(text))  # each a text of its own
    return text.split(by)


def at(value: Any, which: Any = 0) -> Any:
    """An element of a list or a letter of a text by its place (from 0, from the end below zero), a field of an object by its name
    ("customer.email"); nothing where there is none."""
    if is_nothing(value):
        return NotThere()
    if isinstance(value, Mapping):
        found = fields.at(value, which) if isinstance(value, dict) and isinstance(which, str) else value.get(which, fields.MISSING)
        return NotThere(obj=value, name=which) if found is fields.MISSING else found
    if not isinstance(value, (list, tuple, str)):
        raise Explained(NO_PARTS)
    if isinstance(which, str):
        raise Explained(NO_FIELDS)
    there = isinstance(which, int) and -len(value) <= which < len(value)
    return value[which] if there else NotThere(obj=value, name=which)


def if_empty(value: Any, other: Any = "") -> Any:
    """The value, or another one in place of nothing, a text with nothing to see in it, an empty list or object; 0 and no are something."""
    empty = is_nothing(value) or is_blank(value) or (isinstance(value, (list, tuple, Mapping)) and not value)
    return other if empty else value


def cut(value: Any, start: int = 0, end: int | None = None) -> Any:
    """The characters of a text, or the elements of a list, from one place to before another; from the end below zero."""
    if is_nothing(value):
        return NotThere()
    return (value if isinstance(value, (list, tuple)) else _text(value))[start:end]


def pad(value: Any, length: int, sign: Any = "0") -> Any:
    """A text filled up from the left to a length: 7 is 0007."""
    if is_nothing(value):
        return NotThere()
    if len(sign := written(sign)) != 1:
        raise Explained(ONE_SIGN)
    check_width(length)
    return _text(value).rjust(length, sign)


def wrap(value: Any, before: Any = "", after: Any = "") -> str:
    """The value as a text between two others."""
    return concat([written(before), written(value), written(after)])


def extract(value: Any, pattern: Any) -> str:
    """The first part of a text a pattern fits, or a "number", an "email", a "url"; empty when there is none."""
    return patterns.extract(None if is_nothing(value) else value, FOUND.get(pattern, pattern) if isinstance(pattern, str) else pattern)


def date(value: Any, pattern: Any = "", zone: Any = "UTC", written_as: Any = "") -> Any:
    """A date in a pattern of YYYY MM DD HH mm ss (ISO when it is empty) and a time zone; `written_as`: the pattern the value is in,
    when it is not one that is known by itself."""
    if is_nothing(value) or value == "":
        return NotThere()
    pattern, written_as = written(pattern), written(written_as)
    if max(len(pattern), len(written_as)) > MOST_PATTERN:
        raise Explained(LONG_PATTERN, count=MOST_PATTERN)
    try:
        place = dates.zone_of(zone)
        if isinstance(value, datetime) and value.tzinfo:
            moment = value
        else:
            moment = dates.read(value.isoformat() if isinstance(value, Date) else value, place, written_as)
        return dates.written(moment.astimezone(place), pattern)
    except StepFailed as failed:
        raise Explained(failed.message, **{name: begun(one, SHOWN) for name, one in failed.values.items()}) from None
    except (OverflowError, ValueError):  # a year before 1
        raise Explained(dates.NO_DATE, value=begun(written(value), SHOWN)) from None


def amount(value: Any) -> int | float:
    """The number a value is, or writes as a text the way people do: "1 250,50"."""
    if isinstance(value, Undefined):
        raise of_nothing(value)
    if value is None:
        raise Explained(EMPTY)
    if isinstance(value, str):
        found = amount_of(_APOSTROPHE.sub("", value).replace("−", "-")) if len(value) <= MAX_DIGITS else None
    else:
        found = amount_of(value)
    if found is None:
        raise Explained(NOT_A_NUMBER, value=begun(written(value), SHOWN))
    return found


def _exact(value: Any) -> int | Decimal:
    """A whole number as it is, 0.1 as one tenth, not as the floating point nearest to it."""
    found = amount(value)
    return _bounded(found) if isinstance(found, int) else Decimal(repr(found))


def _bounded(found: int | Decimal) -> int | Decimal:
    """Refuse a number of more digits than a text of one may have: to write it in tens takes the square of them, in one call that nothing
    ends (review of plan 91: fourteen factors held the server for sixteen seconds)."""
    if abs(found) >= LARGEST if isinstance(found, int) else found.adjusted() >= MAX_DIGITS:
        raise Explained(TOO_LARGE)
    return found


def _plain(found: int | Decimal) -> int | float:
    found = _bounded(found)
    return int(found) if found == found.to_integral_value() else float(found)


def _reckoned(of_whole: Callable[[int, int], int], exactly: Callable[[Any, Any], Decimal]) -> Callable[[Any, Any], int | float]:
    def reckoned(value: Any, other: Any) -> int | float:
        left, right = _exact(value), _exact(other)
        if isinstance(left, int) and isinstance(right, int):
            return int(_bounded(of_whole(left, right)))
        return _plain(exactly(left, right))

    return reckoned


def divided_by(value: Any, other: Any) -> int | float:
    left, right = _exact(value), _exact(other)
    if not right:
        raise Explained(BY_ZERO)
    if isinstance(left, int) and isinstance(right, int) and not left % right:
        return left // right
    return _plain(ON_A_BILL.divide(left, right))


def rounded(value: Any, places: int = 0, way: str = "") -> int | float:
    """The number to so many decimals (tens and hundreds below zero), a half away from zero, or always "up" or "down"."""
    found = _exact(value)
    if isinstance(places, bool) or not isinstance(places, int) or abs(places) > MAX_DECIMALS or way not in WAYS:
        raise SecurityError(f'rounded takes up to {MAX_DECIMALS} decimals, and "up" or "down"')
    if isinstance(found, int):
        if places >= 0:
            return found
        found = Decimal(found)
    if found.adjusted() + places > MAX_DECIMALS:  # so large that nothing of it is rounded
        return _plain(found)
    return _plain(found.quantize(Decimal(1).scaleb(-places), WAYS[way], ON_A_BILL))


def _elements(value: Any) -> list[Any]:
    if not isinstance(value, (list, tuple)):
        raise Explained(NO_LIST)
    return list(few(value))


def _field(one: Any, name: str) -> Any:
    """The element itself, or its field; None where it has none."""
    if not name:
        return one
    found = fields.at(one, name)
    return None if found is fields.MISSING else found


def _weighed(value: Any) -> Any:
    """What it takes to compare a value: a text in small letters, a list or an object as JSON."""
    charge(4 * estimated_size(value))
    return value


def pluck(value: Any, name: Any) -> Any:
    """A field of each element of a list, by its name ("who.name" for one deeper)."""
    return NotThere() if is_nothing(value) else [_field(one, written(name)) for one in _elements(value)]


def ordered(value: Any, field: Any = "", reverse: bool = False) -> Any:
    """The elements of a list by themselves or by a field, in the order of the step Sort: numbers, also those written in texts, then
    texts, then the rest; an empty one last either way."""
    if is_nothing(value):
        return NotThere()
    there, empty = [], []
    for one in _elements(value):
        key = _weighed(_field(one, written(field)))
        (empty if is_nothing(key) or is_blank(key) else there).append((key, one))
    read = amounts(key for key, _one in there)
    there.sort(key=lambda pair: order(pair[0], read), reverse=bool(reverse))
    return [one for _key, one in there + empty]


def distinct(value: Any, field: Any = "") -> Any:
    """The elements of a list, or those of a field, each once: the first of the same, as the step Remove duplicates has it."""
    if is_nothing(value):
        return NotThere()
    seen: set[str] = set()
    found = [(join_key(_weighed(_field(one, written(field)))), one) for one in _elements(value)]
    return [one for key, one in found if not (key in seen or seen.add(key))]


_MAKING = {"amount": amount, "cut": cut, "date": date, "distinct": distinct, "divided_by": divided_by, "extract": extract,
           "minus": _reckoned(operator.sub, ON_A_BILL.subtract), "ordered": ordered, "pad": pad, "pluck": pluck,
           "plus": _reckoned(operator.add, ON_A_BILL.add), "rounded": rounded, "split": split,
           "times": _reckoned(operator.mul, ON_A_BILL.multiply), "wrap": wrap}
# `at` and `if_empty` make nothing: what they give is there
FILTERS: dict[str, Callable[..., Any]] = {"at": at, "if_empty": if_empty, **{name: making(one) for name, one in _MAKING.items()}}
