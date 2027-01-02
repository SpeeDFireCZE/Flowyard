# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps an expression or the Code step's JavaScript reads by their names: steps["Order"][0].id, steps['Order'],
steps.Order and steps.get("Order"); so with origin, the item of a step this one was made of (engine/links.py). A name
nobody has gives nothing, without an error: the check of a definition says so. The editor puts a step's new name where the
old one stood (frontend/src/stepNames.js); stepNames.cases.json holds the cases both read."""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any, NamedTuple

from .engine.expressions import split

_TEXT = r'"[^"\\]*(?:\\.[^"\\]*)*"' r"|'[^'\\]*(?:\\.[^'\\]*)*'"
_QUOTED = _TEXT + r"|`[^`\\$]*(?:\\.[^`\\$]*)*`"
# never a field called steps of something else (json.steps["x"]); {...steps["x"][0]} is no field
READ = re.compile(rf"""(?:^|\.\.\.|[^\w$.\])])(?P<mapping>steps|origin)\s*(?:
    (?:\?\.\s*)?\[\s*(?P<in_brackets>{_QUOTED})\s*\]
    |\??\.\s*get\(\s*(?P<in_get>{_QUOTED})
    |\??\.\s*(?P<word>[^\W\d]\w*))""", re.VERBOSE | re.DOTALL)
_PIECE = re.compile(_TEXT + r'''|\{\{|\}\}|[()\[\]{}"']''', re.DOTALL)
OF_THE_MAPPING = ("get", "items", "keys", "values", "copy")  # steps.items(): no step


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


def _name(found: re.Match[str]) -> str | None:
    """The name that READ found; None for what a mapping can do (steps.items())."""
    if quoted := found["in_brackets"] or found["in_get"]:
        return _written(quoted)
    return None if found["word"] in OF_THE_MAPPING else found["word"]


def _readings(part: str) -> Iterator[tuple[str, str]]:
    """Each step that an expression or a program reads by its name: ("steps" or "origin", the name)."""
    for found in READ.finditer(part):
        if (name := _name(found)) is not None:
            yield found["mapping"], name


def _parts(value: Any, *, code: bool) -> Iterator[str]:
    """What may read a step in a parameter's value: the {{ }} of its texts, or the whole text of JavaScript (`code`)."""
    if isinstance(value, str):
        if "steps" in value or "origin" in value:
            yield from [value] if code else _expressions(value)
    elif isinstance(value, (dict, list)):
        for one in value.values() if isinstance(value, dict) else value:  # a key is no expression (engine/expressions.py)
            yield from _parts(one, code=code)


def named(value: Any, *, code: bool = False) -> Iterator[str]:
    """The names of the steps a parameter's value reads: in its {{ }}, or anywhere in JavaScript (`code`)."""
    for part in _parts(value, code=code):
        for _mapping, name in _readings(part):
            yield name


def _is_program(node: dict[str, Any], param: str) -> bool:
    """Whether a parameter of a step is JavaScript: the program of Code."""
    return node["type"] == "code" and param == "code"


def read_by_param(node: dict[str, Any], name: str) -> set[str]:
    """named() of a parameter of a step."""
    return set(named(node["params"][name], code=_is_program(node, name)))


class Reads(NamedTuple):
    """What a step reads of other steps in all its parameters."""
    names: set[str]
    origins: set[str]  # of them those of `origin`, which goes from an item to the one it was made of, through the steps between
    anything: bool  # whether it reads them by names that only the run knows, or all of them: steps[json.which], steps.values()


# In an expression every word that READ leaves is a reading, but one in quotes and the name of an argument: dict(steps=1)
_LITERALS = re.compile(r"\"(?:[^\"\\]|\\.)*+\"?|'(?:[^'\\]|\\.)*+'?", re.DOTALL)  # also one that does not end
_MORE = re.compile(r"(?<![\w$.])(?:steps|origin)\b(?!\s*=(?!=))")  # no field of something else, as in READ
# The pieces of JavaScript that are no code, and what begins and ends one in backticks, which may hold some
_PIECES = re.compile(
    r"//[^\n]*|/\*(?:.*?\*/|.*)"  # comments
    r"|\"(?:[^\"\\\n]|\\.)*+\"?|'(?:[^'\\\n]|\\.)*+'?"  # texts: one that does not end goes to the end of its line
    r"|(?:(?<=[(,=:\[!&|?{};>])|(?<=return))\s*+/(?![/*])(?:[^/\\\n\[]|\\.|\[(?:[^\]\\\n]|\\.)*+\]?)*+/?"  # a regular expression, where no division can stand; so too
    r"|[`{}]", re.DOTALL)
_COMMENTS = re.compile(_PIECES.pattern.replace("|[`{}]", r"|`(?:[^`\\]|\\.)*+`?"), re.DOTALL)  # and what may hold what only looks like one
_IN_BACKTICKS = re.compile(r"(?:[^`\\$]|\\.|\$(?!\{))*+(`|\$\{)?", re.DOTALL)  # to its end, or to the code in it
# In its code only what surely is a reading. A program has `steps` alone, and no `origin`
_MORE_IN_CODE = re.compile(
    rf"(?<![\w$.])steps\s*(?:(?:\?\.\s*)?\[|\??\.\s*(?:{'|'.join(OF_THE_MAPPING)})\b)"  # steps[item.which], and what a mapping can do
    r"|(?:[=(,:?&|!\[{>]|\.\.\.|\b(?:in|of|return)\b)\s*steps\s*(?=[;,)\]}\n|&?]|$)"  # all of them given on: = steps; f(steps), ...steps, steps ?? {}
    r"|\?\s*steps\s*:")  # ok ? steps : {}, while { steps: 3 } names a field
# Where it declares a name of its own
_OWN = re.compile(
    r"\b(?:const|let|var|function|class)\s+(steps)\b"  # const steps = …
    r"|(?<![\w$.])(steps)\s*=(?!=)"  # let n = 0, steps = 2; and steps => …
    r"|\b(?:const|let|var)\s*[{\[]([^={}\[\];]{0,500})[}\]]\s*(?:=|of\b)"  # const { steps } = …, for (const { steps } of …
    r"|\(([^()]{0,500})\)\s*=>"  # (steps, index) => …
    r"|\bfunction\b(?:\s+\w+)?\s*\(([^()]{0,500})\)")  # function last(steps) …; the brackets of `if` and `for` declare nothing


def _has_steps_of_its_own(program: str) -> bool:
    return any(re.search(r"\bsteps\b", piece) for found in _OWN.findall(program) for piece in found)


def _only_code(program: str) -> str:
    """A program without its comments, texts and regular expressions; the code in a text in backticks stays, in braces."""
    kept: list[str] = []
    at = 0
    open_braces: list[int] = []  # of the code in each text in backticks that has begun: how many { of its own are open
    while found := _PIECES.search(program, at):
        kept.append(program[at:found.start()])
        at, piece = found.end(), found[0]
        ends_code = piece == "}" and bool(open_braces) and not open_braces[-1]
        if piece in ("{", "}") and not ends_code:
            if open_braces:
                open_braces[-1] += 1 if piece == "{" else -1
            kept.append(piece)
        elif piece == "`" or ends_code:  # the text begins, or goes on behind its code
            if ends_code:
                open_braces.pop()
            kept.append("} " if ends_code else " ")
            text = _IN_BACKTICKS.match(program, at)
            at = text.end()
            if text[1] == "${":
                open_braces.append(0)
                kept.append("{")
        else:
            kept.append(" ")
    return "".join(kept) + program[at:]


def _reads_more(part: str, *, code: bool) -> bool:
    """Whether an expression or a program reads steps in another way than by the names that named() gives. Of a program only what surely is
    such a reading: what comes before pinned data would run for nothing."""
    rest = READ.sub(lambda found: found[0] if _name(found) is None else " ", part)  # without those by name
    if not code:
        return _MORE.search(_LITERALS.sub('""', rest)) is not None
    program = _only_code(rest)
    return _MORE_IN_CODE.search(program) is not None and not _has_steps_of_its_own(program)


def read_in(node: dict[str, Any]) -> Reads:
    """What a step reads of others."""
    names, origins, anything = set(), set(), False
    for param, value in (node.get("params") or {}).items():
        code = _is_program(node, param)
        for part in _parts(value, code=code):
            if code:  # a step named in a comment is not read
                part = _COMMENTS.sub(lambda found: " " if found[0].startswith(("//", "/*")) else found[0], part)
            for mapping, name in _readings(part):
                if mapping == "steps" or not code:
                    names.add(name)
                if mapping == "origin" and not code:
                    origins.add(name)
            anything = anything or _reads_more(part, code=code)
    return Reads(names, origins, anything)
