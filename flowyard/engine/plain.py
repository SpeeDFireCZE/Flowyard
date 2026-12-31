# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an expression gives, as plain data or as text (expressions.py): counted against the evaluation's budget as it is
made (limits.py)."""
from __future__ import annotations

import itertools
import json
import math
import re
import sys
from collections.abc import ItemsView, Iterable, Iterator, KeysView, Mapping, ValuesView
from datetime import date
from decimal import Decimal
from json.encoder import encode_basestring
from types import BuiltinMethodType, FunctionType, GeneratorType, MethodType
from typing import Any

from jinja2 import Undefined

from ..strict_json import whole
from .limits import NEW, charge, give_back, own, room

ONCE = (Iterator, KeysView, ValuesView, ItemsView)  # what is gone through once, or only shows an object
METHOD = (BuiltinMethodType, MethodType, FunctionType)  # of an object, or in its place (sandbox.wrap_str_format)
OFTEN = 2**20  # bytes after which a copy tells the budget what it took
AT_ONCE = 32
ESCAPED = '"\\\b\f\n\r\t'  # two letters each in JSON
CONTROLS = "".join(one for one in map(chr, range(32)) if one not in ESCAPED)  # six
SHORT = 1000  # letters of a text written once more only to see how long it gets
# in a JSON text: whether it may hold a number Python writes in a way of its own (10.0, 1e-05); such a one, or a text to pass over
OWN_NUMBER = re.compile(r"[0-9](?:\.0(?![0-9])|e[+-])")
NUMBER_OR_TEXT = re.compile(r'"(?:[^"\\]|\\.)*"|-?[0-9]+(?:\.[0-9]+)?e[+-][0-9]+|-?[0-9]+\.0(?![0-9])')


def each(values: Iterable[Any], size: int = NEW) -> Iterator[Any]:
    """The values, each counted as a small object of its own, a few at a time: a workflow looks through the thousands of
    another step for each of its items."""
    for some in itertools.batched(values, AT_ONCE):
        charge(size * len(some))
        yield from some


def listed(value: Any) -> list[Any]:
    """A list of it. The letters of a text, the numbers of a range and the pairs of an object are objects made for it; what
    a list holds is there, and what a filter gives was counted as it came."""
    return list(value if isinstance(value, (list, tuple, set, frozenset, GeneratorType)) else each(value))


def _copied(value: Any) -> tuple[Any, int, int]:
    """(plain(value), the bytes its lists and objects take, the letters of its texts), both counted."""
    taken = letters = told = 0

    def copy(one: Any) -> Any:
        nonlocal taken, letters, told
        kind = type(one)
        if kind is str:
            letters += len(one)
            return whole(one)
        if one is None or kind is bool:
            return one
        if kind is int:
            letters += one.bit_length() // 3 + 1
            return one
        if isinstance(one, float):
            letters += 1
            return one if math.isfinite(one) else None
        if isinstance(one, Mapping):
            found: Any = {}
            for key, inner in one.items():
                name = whole(key if type(key) is str else str(key))
                letters += len(name)
                found[name] = copy(inner)
        elif isinstance(one, (list, tuple, set, frozenset, range, *ONCE)):
            found = listed(one)  # as long as it is: one that grows element by element takes more
            for at, inner in enumerate(found):
                found[at] = copy(inner)
        elif isinstance(one, (Undefined, *METHOD)):
            return None
        elif isinstance(one, date):  # a datetime too
            return one.isoformat()
        else:
            return one.decode("utf-8", "replace") if isinstance(one, bytes) else str(one)
        taken += sys.getsizeof(found)
        if taken + letters - told > OFTEN:
            charge(taken + letters - told)
            told = taken + letters
        return found

    found = copy(value)
    charge(taken + letters - told)
    return found, taken, letters


def plain(value: Any) -> Any:
    """`value` as plain data, all of it new: a step that writes into what an expression gave it never writes into the
    item (audit of 24. 12.: other branches and steps read the change). What is gone through once (a filter's, an
    object's keys) is a list; NaN and infinity are null, times ISO text."""
    return _copied(value)[0]


def native(value: Any) -> Any:
    """What a parameter that is one {{ }} gets: a text, a whole number, yes, no and nothing as they are, all else as
    plain() writes it. A date is ISO text: {{ now }} in a JSON body failed the call (audit of 24. 12. 2026)."""
    if isinstance(value, str):
        return whole(value)
    return value if value is None or isinstance(value, (bool, int)) else plain(value)


def _written(text: str) -> int:
    """The letters a text takes in JSON."""
    if len(text) < SHORT:
        return len(encode_basestring(text))
    # one after another in Python: in one call of C they would let nobody else go on until the last is counted
    return len(text) + 2 + sum(text.count(one) for one in ESCAPED) + 5 * sum(text.count(one) for one in CONTROLS)


def width(text: str) -> int:
    """The bytes each letter of a text takes where it stands beside others."""
    if text.isascii():
        return 1
    if len(text) < SHORT:
        return 4 if max(text) > "\uffff" else 2
    return 4 if sys.getsizeof(text) >= 4 * len(text) else 2


def _measured(value: Any, indent: int) -> tuple[int, bool]:
    """(the bytes the value takes as JSON, whether it holds what JSON does not know: NaN, a date, a key that is no text);
    refused as soon as it is more than what is left."""
    letters = told = pieces = 0
    wide, odd = 1, False

    def text(one: str) -> None:
        nonlocal letters, wide
        letters += _written(one)
        if wide < 4:
            wide = max(wide, width(one))

    def look(one: Any, margin: int) -> None:
        nonlocal letters, told, pieces, odd
        if letters - told > OFTEN:
            charge(0)
            room(letters)
            told = letters
        kind = type(one)
        if kind is str:
            text(one)
        elif kind is int:
            letters += one.bit_length() // 3 + 2
        elif kind is float:
            letters += 25
            odd = odd or not math.isfinite(one)
        elif kind is dict or kind is list or kind is tuple:
            margin += indent
            pieces += len(one)
            letters += 3 + (len(one) + 1) * (margin + 4)
            if kind is dict:
                for key, inner in one.items():
                    if type(key) is str:
                        text(key)
                    else:
                        odd = True
                    look(inner, margin)
            else:
                for inner in one:
                    look(inner, margin)
        elif one is None or kind is bool:
            letters += 5
        else:
            odd = True

    look(value, 0)
    # written with an indent, each piece is a text of its own first
    return letters * wide + (pieces * NEW if indent else 0), odd


def written_number(value: float) -> str:
    """A number as everybody but Python writes it: 10 for 10.0, 0.00001 for 1e-05, 1e-7 for 1e-07."""
    if not math.isfinite(value):
        return str(value)
    if value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    mantissa, _sign, exponent = repr(value).partition("e")
    if not exponent:
        return mantissa
    return format(Decimal(repr(value)), "f") if 1e-6 <= abs(value) < 1 else f"{mantissa}e{int(exponent):+d}"


def as_json(value: Any, *, indent: int | None = None, sort_keys: bool = False, close: bool = False) -> str:
    """The value as JSON text, for the caller to count (own); `close`: without a blank where there is no indent."""
    size, odd = _measured(value, indent or 0)
    taken = letters = 0
    if odd:
        value, taken, letters = _copied(value)
        size, _ = _measured(value, indent or 0)
    room(size)
    give_back(taken + letters)  # the copy goes with this call
    return json.dumps(value, ensure_ascii=False, indent=indent, sort_keys=sort_keys, separators=(",", ":") if close and indent is None else None)


def stringified(value: Any, indent: int | None) -> str:
    """The value as JSON.stringify of JavaScript writes it, for the caller to count."""
    text = as_json(value, indent=indent, close=True)
    if not OWN_NUMBER.search(text):
        return text
    room(sys.getsizeof(text))
    return NUMBER_OR_TEXT.sub(lambda found: found[0] if found[0][0] == '"' else written_number(float(found[0])), text)


def finalize(value: Any) -> Any:
    """A value in a text: nothing for none, true and false as JSON writes them, lists and objects as JSON, 10 for 10.0."""
    if value is None or isinstance(value, (Undefined, *METHOD)):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, bytes):  # as plain() gives them
        value = value.decode("utf-8", "replace")
    if isinstance(value, str):
        return own(value)
    if isinstance(value, (Mapping, list, tuple, *ONCE)):
        return own(as_json(value))
    if isinstance(value, date):
        return value.isoformat()
    return written_number(value) if isinstance(value, float) else value


def is_nothing(value: Any) -> bool:
    return value is None or isinstance(value, Undefined)


def written(value: Any, nothing: Any = "") -> Any:
    """The value as it stands in a text: nothing is empty (or `nothing`, as text(none)), yes is true, a list or an object is
    JSON."""
    return nothing if is_nothing(value) else str(finalize(value))


def text_of(value: Any) -> str:
    """A value as it stands in a text, for all that makes one of it: `| trim` behind an empty field gave the word None (plan 95). A time
    stands as it always has there, 2026-12-29 17:05:00+00:00: workflows cut the hour out of it."""
    return str(value) if isinstance(value, (str, date)) else written(value)
