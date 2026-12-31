# SPDX-License-Identifier: AGPL-3.0-or-later
"""A text with places for values, `%s` and `{}`, in an expression (filters.py, sandbox.py): what it may make, asked before it is done, and
the values as it takes them."""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from string import Formatter
from sys import getsizeof
from typing import Any

from jinja2.sandbox import SecurityError

from .limits import room, turns
from .plain import text_of, width

PIECE = 2**20  # letters looked through at once
_KIND = re.compile(r"[%A-Za-z]")  # the sign that a place for `%` ends with


class _Yes(int):
    """Yes and no in a pattern: `true` where it takes a text, 1 where it takes a number."""

    def __str__(self) -> str:
        return "true" if self else "false"

    def __repr__(self) -> str:
        return str(bool(self))


def _made(value: Any, as_text: bool) -> Any:
    if isinstance(value, bool):
        return _Yes(value)
    return text_of(value) if as_text else value


class _Named:
    """The values of an object for the places of a text with names, each made as it is asked for: an item may be large. Those in `kept` stay as
    they are."""

    def __init__(self, given: Mapping[str, Any], kept: set[str | None]) -> None:
        self._given, self._kept = given, kept

    def __getitem__(self, name: str) -> Any:
        return _made(self._given[name], name not in self._kept)

    def __str__(self) -> str:  # "%s" beside "%(a)s"
        return text_of(self._given)


def for_percent(template: str, given: Any) -> Any:
    """What stands behind `%` as the text before it takes it: where that asks for a text (%s) a value as a text has it, nothing for nothing
    and a list as JSON; where it asks for a number (%d, %.2f) as it is."""
    places = [(name, kind) for name, _written, kind in _places(template) if kind != "%"]
    has_names = any(name is not None for name, _kind in places)
    if isinstance(given, Mapping) and (has_names or not places):
        return _Named(given, {name for name, kind in places if kind != "s"})
    if has_names:
        return given
    values = given if isinstance(given, tuple) else (given,)
    return tuple(_made(one, at < len(places) and places[at][1] == "s") for at, one in enumerate(values))


def for_format(template: str, args: tuple[Any, ...], named: Mapping[str, Any]) -> tuple[tuple[Any, ...], _Named]:
    """The same for the {} of a text. A value whose place says how it is written ({:.2f}), or takes a part of it ({0[a]}), stays as it is."""
    kept, unnamed = set(), 0
    for (_text, place, written, conversion), _turn in zip(Formatter().parse(template), turns(), strict=False):
        if place is None:  # only the text behind the last one
            continue
        name = place.partition("[")[0].partition(".")[0]
        is_part = name != place
        if not name:
            name, unnamed = str(unnamed), unnamed + 1
        if written or conversion or is_part:
            kept.add(name)
    return tuple(_made(one, str(at) not in kept) for at, one in enumerate(args)), _Named(named, kept)


def python_size(value: Any) -> int:
    """The bytes the value takes as Python writes it, at most; refused as soon as it is more than what is left."""
    if isinstance(value, str):
        return getsizeof(value)
    letters, wide, stack = 100, 1, [value]
    for _turn in turns():
        if not stack:
            break
        one = stack.pop()
        if isinstance(one, str):  # its escapes are in it once it is written, a piece at a time
            letters += one.count("'") + sum(len(repr(one[at:at + PIECE])) for at in range(0, len(one) or 1, PIECE))
            wide = max(wide, width(one))
            room(letters * wide)
        elif isinstance(one, bytes):
            letters += 4 * len(one) + 3
        elif isinstance(one, Mapping):
            letters += 4 * len(one) + 2
            stack += [*one.keys(), *one.values()]
        elif isinstance(one, (list, tuple)):
            letters += 2 * len(one) + 2
            stack += one
        else:
            letters += one.bit_length() // 3 + 2 if type(one) is int else 100
    return letters * wide


def _widths(field: str) -> int:
    """The numbers in a format's field added up, each digit by digit (12 as 1 and 12), so never too few; none of five digits or more."""
    total = number = digits = 0
    for sign in field:
        if not sign.isdecimal():
            number = digits = 0
            continue
        digits += 1
        if digits > 4:
            raise SecurityError("format width or precision is too large")
        number = number * 10 + int(sign)
        total += number
    return total


def str_format(template: str) -> tuple[int, int, bool]:
    """(the fields of a text for str.format, their widths added up, whether one is written as Python writes it), none too
    wide and none inside another; one pass."""
    fields = widths = 0
    at, end = template.find("{"), -1
    for _turn in turns():
        if at < 0:
            break
        if end < at:  # looked for once for all the fields before it
            end = template.find("}", at)
            end = len(template) if end < 0 else end
        more = template.find("{", at + 1)
        if 0 <= more < end:  # a "{{", or a field within this one
            if ":" in template[at:more]:
                raise SecurityError("nested format fields are not allowed")
        else:
            fields += 1
            widths += _widths(template[at:end])
        at = more
    return fields, widths, "!" in template


def _places(template: str) -> Iterator[tuple[str | None, str, str]]:
    """The places of a text for `%`, "%%" among them: (its name or None, what stands behind that, the letter that says what goes in); one pass."""
    at, last = 0, template.rfind(")")  # behind the last one no place has a name
    for _turn in turns():
        if (at := template.find("%", at)) < 0:
            break
        at, name = at + 1, None
        if template.startswith("(", at) and at < last:
            end = template.find(")", at)
            name, at = template[at + 1:end], end + 1
        kind = _KIND.search(template, at)
        end = kind.start() if kind else len(template)
        yield name, template[at:end], template[end:end + 1]
        at = end + 1


def percent_format(template: str) -> tuple[int, int, bool]:
    """As str_format() of a text for `%`, no width given as `*`."""
    fields, widths, quoted = 0, 0, False
    for _name, written, kind in _places(template):
        if "*" in written:
            raise SecurityError("format width or precision is too large")
        fields += 1
        widths += _widths(written)
        quoted = quoted or kind in ("r", "a")
    return fields, widths, quoted


def check_format(template: str, found: tuple[int, int, bool], values: Iterable[Any]) -> None:
    fields, widths, quoted = found
    longest = max(map(python_size, values), default=0) * (10 if quoted else 1)  # "\\U0001f600" of one letter
    room(4 * (len(template) + widths) + fields * longest)
