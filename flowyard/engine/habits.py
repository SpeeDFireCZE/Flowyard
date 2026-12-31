# SPDX-License-Identifier: AGPL-3.0-or-later
"""The names JavaScript has for what a text, a list and a number can do: whoever comes from n8n writes json.url.split('/').pop() (the
owner, 28. 12.). The import rewrites them (foreign/written.py); here they are read as somebody typed them. Nothing changes the data:
`pop` gives the last element and leaves it in its list. What both languages have under one name (`split`, `replace`: all of them)
stays Python's. What each makes is counted where it is called (sandbox.call)."""
from __future__ import annotations

from collections.abc import Callable
from itertools import chain
from sys import getsizeof
from typing import Any

from .filters import check_join, concat, decimals, few, small
from .limits import room
from .plain import written

# Of a text: what Python calls it, so the sandbox looks at it as at that
SAME = {"endsWith": "endswith", "indexOf": "find", "lastIndexOf": "rfind", "padEnd": "ljust", "padStart": "rjust", "replaceAll": "replace",
        "startsWith": "startswith", "toLowerCase": "lower", "toUpperCase": "upper", "trim": "strip", "trimEnd": "rstrip", "trimStart": "lstrip"}


def _at(value: Any, place: int = 0) -> Any:
    return value[place] if -len(value) <= place < len(value) else None


def _pop(value: list[Any], place: int = -1) -> Any:
    return _at(value, place)


def _cut(value: Any, start: int = 0, end: int | None = None) -> Any:
    return value[start:end]


def _between(value: str, start: int, end: int | None = None) -> str:
    """substring: the two in either order, nothing below zero."""
    first, last = sorted((max(start, 0), len(value) if end is None else max(end, 0)))
    return value[first:last]


def _found_at(value: list[Any], sought: Any) -> int:
    """Its place, -1 when it is not there; true is no 1, as there."""
    return next((at for at, one in enumerate(value) if one == sought and isinstance(one, bool) == isinstance(sought, bool)), -1)


def _joined(value: list[Any], between: Any = ",") -> str:
    parts, between = [*map(written, value)], written(between)
    check_join(between, parts)
    return between.join(parts)


def _with(value: list[Any], *more: Any) -> list[Any]:
    parts = [one if isinstance(one, (list, tuple)) else [one] for one in more]
    room(getsizeof(value) + sum(map(getsizeof, parts)))
    return [*chain(value, *parts)]


TEXT: dict[str, Callable[..., Any]] = {
    "at": _at, "charAt": lambda value, place=0: value[place:place + 1] if place >= 0 else "",
    "concat": lambda value, *more: concat([value, *map(written, more)]), "includes": lambda value, one: written(one) in value, "slice": _cut,
    "substring": _between, "toString": lambda value: value}
LIST: dict[str, Callable[..., Any]] = {
    "at": _at, "concat": _with, "first": lambda value: _at(value), "includes": lambda value, one: _found_at(value, one) >= 0, "indexOf": _found_at,
    "join": _joined, "last": _pop, "pop": _pop, "reverse": lambda value: value[::-1], "shift": lambda value: _at(value), "slice": _cut,
    "sort": lambda value: sorted(few(value), key=small)}
NUMBER: dict[str, Callable[..., Any]] = {"toFixed": decimals, "toString": written}
OWN: dict[type, dict[str, Callable[..., Any]]] = {str: TEXT, list: LIST, tuple: LIST, int: NUMBER, float: NUMBER, bool: {"toString": written}}


def of(value: Any, name: str) -> Any:
    """What JavaScript calls `name` of a value; None where it has nothing of the name that is not called so here too."""
    kind = type(value)
    if name == "length" and kind in (str, list, tuple):
        return len(value)
    if kind is str and name in SAME:
        return getattr(value, SAME[name])
    make = OWN.get(kind, {}).get(name)
    if make is None:
        return None

    def method(*given: Any) -> Any:
        return make(value, *given)

    return method
