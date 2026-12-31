# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps an expression or the Code step's JavaScript reads by their names: steps["Order"][0].id, steps['Order'],
steps.Order and steps.get("Order"); so with origin, the item of a step this one was made of (engine/links.py). A name
nobody has gives nothing, without an error: the check of a definition says so. The editor puts a step's new name where the
old one stood (frontend/src/stepNames.js); stepNames.cases.json holds the cases both read."""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

from .engine.expressions import split

_TEXT = r'"[^"\\]*(?:\\.[^"\\]*)*"' r"|'[^'\\]*(?:\\.[^'\\]*)*'"
_QUOTED = _TEXT + r"|`[^`\\$]*(?:\\.[^`\\$]*)*`"
# never a field called steps of something else (json.steps["x"]); {...steps["x"][0]} is no field
READ = re.compile(rf"""(?:^|\.\.\.|[^\w$.\])])(?:steps|origin)\s*(?:(?:\?\.\s*)?\[\s*({_QUOTED})\s*\]|\??\.\s*get\(\s*({_QUOTED})|\??\.\s*([^\W\d]\w*))""",
                  re.DOTALL)
_PIECE = re.compile(_TEXT + r'''|\{\{|\}\}|[()\[\]{}"']''', re.DOTALL)
OF_THE_MAPPING = frozenset({"get", "items", "keys", "values", "copy"})  # steps.items(): no step


def _written(quoted: str) -> str:
    """The text of a literal."""
    try:
        return json.loads(quoted)
    except ValueError:  # in single quotes or backticks, or an escape JSON does not have
        return re.sub(r"\\(.)", r"\1", quoted[1:-1], flags=re.DOTALL)


def _end_of(text: str, start: int) -> int:
    """Where the expression begun at `start` ends, as the engine reads it: a }} in a text or in brackets ends none. -1: it
    cannot be read so."""
    depth, at = 0, start + 2
    while found := _PIECE.search(text, at):
        piece, at = found[0], found.end()
        if piece == "}}" and depth == 0:
            return at
        if piece in ("{{", '"', "'"):
            return -1
        if piece in "([{":
            depth += 1
        elif piece == "}}" or piece in ")]}":
            if depth == 0:
                return -1
            depth -= 1
            at -= len(piece) - 1  # the second brace is looked at by itself
    return -1


def _expressions(text: str) -> list[str]:
    """The {{ }} of a text; one in which an expression cannot be read is taken apart at every }}."""
    found, at = [], 0
    while (start := text.find("{{", at)) >= 0:
        if (at := _end_of(text, start)) < 0:
            return split(text)[1]
        found.append(text[start:at])
    return found


def is_expression(text: str) -> bool:
    """Whether a text is one {{ }} from its beginning to its end, with something in it, as the editor's fields.js has it."""
    whole = text.strip()
    return _expressions(whole) == [whole] and bool(whole[2:-2].strip())


def named(text: str, *, code: bool = False) -> Iterator[str]:
    """The names of the steps a parameter's text reads: in its {{ }}, or anywhere in JavaScript (`code`)."""
    for part in [text] if code else _expressions(text):
        for in_brackets, in_get, word in READ.findall(part):
            if in_brackets or in_get:
                yield _written(in_brackets or in_get)
            elif word not in OF_THE_MAPPING:
                yield word


def read_by(value: Any, *, code: bool = False) -> set[str]:
    """named() of every text of a parameter's value."""
    if isinstance(value, str):
        return set(named(value, code=code)) if "steps" in value or "origin" in value else set()
    if isinstance(value, dict):
        value = list(value.values())  # a key is no expression (engine/expressions.py)
    return set().union(*(read_by(one, code=code) for one in value)) if isinstance(value, list) else set()
