# SPDX-License-Identifier: AGPL-3.0-or-later
"""JSON as somebody else wrote it. Python's reader takes NaN, Infinity and 1e999, which are no JSON, and which PostgreSQL
and a browser refuse; and it breaks in another way on data nested ten thousand deep. Here each is a JSONDecodeError. And
half of a character, as of an emoji somebody's program cut in two, becomes �: no UTF-8 can write it, so a workflow or a
run that held one was kept and never shown again, and a step that was refused with one broke its run (audit of 24. 12.
2026)."""
from __future__ import annotations

import json
import math
import re
from typing import Any

_HALF = re.compile("[\ud800-\udfff]")


def whole(text: str) -> str:
    """The text with � in place of each half of a character; two that belong together, as JavaScript writes an emoji, are
    the character."""
    if text.isascii() or not _HALF.search(text):
        return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def whole_data(value: Any) -> Any:
    """The data with every text of it whole."""
    if isinstance(value, str):
        return whole(value)
    if isinstance(value, list):
        return [whole_data(one) for one in value]
    return {whole(key): whole_data(one) for key, one in value.items()} if isinstance(value, dict) else value


def _may_hold_halves(text: str | bytes) -> bool:
    """Whether the JSON escapes a character, or holds a half of one as it is (in bytes: what UTF-8 begins one with, or
    another encoding): seldom, so most data is not looked through again."""
    if isinstance(text, str):
        return "\\u" in text or not text.isascii() and _HALF.search(text) is not None
    return b"\\u" in text or b"\xed" in text or b"\0" in text


def _no_constant(name: str) -> Any:
    raise json.JSONDecodeError(f"{name} is no JSON", name, 0)


def _finite(text: str) -> float:
    """A number as float: 1e999 is as infinite as Infinity."""
    found = float(text)
    return found if math.isfinite(found) else _no_constant(text)


def same(one: Any, other: Any) -> bool:
    """Whether two values are the same JSON. To Python 1 is True and 1.0: a change of one into the other was none."""
    return (one == other) is True and json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True)


def same_after_a_browser(one: Any, other: Any) -> bool:
    """same() of what the editor may have read and sent back: 30.0 is 30 to it, and nobody changed it."""
    return (one == other) is True and _same_kinds(one, other)


def _same_kinds(one: Any, other: Any) -> bool:
    if isinstance(one, dict):
        return all(_same_kinds(value, other[key]) for key, value in one.items())
    if isinstance(one, (list, tuple)):
        return all(map(_same_kinds, one, other))
    return isinstance(one, bool) == isinstance(other, bool)


def loads(text: str | bytes, *, odd_numbers: bool = False) -> Any:
    """`odd_numbers`: NaN and infinity are taken, as a service may send them (a run's data has null for them)."""
    try:
        found = json.loads(text) if odd_numbers else json.loads(text, parse_constant=_no_constant, parse_float=_finite)
        return whole_data(found) if _may_hold_halves(text) else found
    except RecursionError:
        raise json.JSONDecodeError("nested too deeply", "", 0) from None
