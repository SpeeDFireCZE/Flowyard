# SPDX-License-Identifier: AGPL-3.0-or-later
"""The texts in quotes of an expression or of a program, and what each is there: what goes out, or only a name of something
(json["api token"], $('Get token'), split(" "), kind == "x"). `Bearer {{ $('Get token').item.json.token }}` holds no typed
secret, though the name of a step stands in a header Authorization.

A file is anybody's: it takes time with the length of the text and nothing else."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

# a name of a field and the sign behind it: "name": , name= , \"name\": , headers["name"] =
NAMED = re.compile(r"""(?<![\w.-])(?P<quote>(?:\\{0,3}["'])?)(?P<name>[\w.-]{1,60}(?: [\w.-]{1,20})?)(?P=quote)(?P<key>\]?)\s{0,9}(?P<sign>[:=]{1,3}|=>)\s{0,9}""")
IN_QUOTES = {sign: rf"[^{sign}\\]*(?:\\.[^{sign}\\]*)*" for sign in "\"'`"}  # what a text in such quotes says
_LITERAL = "|".join(rf"{sign}{said}(?:{sign}|\\?\Z)" for sign, said in IN_QUOTES.items())
_PART = re.compile(rf"(?P<named>{NAMED.pattern})|(?P<text>{_LITERAL})|(?P<word>[\w$]+)|(?P<open>[(\[{{])|(?P<close>[)\]}}])"
                   r"|(?P<compares>[=!]==?|[<>]=?)|(?P<ends>[,;])|(?P<line>\n\s{0,999})", re.DOTALL)
# what these are given only says how: a sign to split at, the name of a step, a pattern of a date
_SAYS_HOW = frozenset("$ $items $node split replace replaceAll startsWith endsWith startswith endswith includes indexOf lastIndexOf find rfind "
                      "index join match test search toFormat format strftime date map selectattr rejectattr sort padStart padEnd rjust ljust get "
                      "round truncate removeprefix removesuffix".split())
_COMPARES = ("==", "===", "!=", "!==", "<", ">", "<=", ">=", "alike")
_COMPARED = re.compile(r"\s{0,9}(?:[=!]=|[<>]|(?:is|in|not)\b)")  # behind a text
_GOES_ON = re.compile(r"[?:|&+.]|(?:or|and|if|else)\b")  # the next line


@dataclass(frozen=True)
class Text:
    start: int
    end: int  # with its quotes
    says: str
    quote: str
    name: str  # what its value stands under: { token: a || "x" }
    given: bool  # it is a value, or may be a part of one


@dataclass
class _Open:
    says_how: bool = False  # what stands in this bracket is a name, or how a method does it
    outside: str = ""  # the name all of the bracket stands under
    name: str = ""  # of the value that is being written in it


def _said(source: str, start: int, end: int) -> str:
    closed = end - start > 1 and source[end - 1] == source[start]
    return source[start + 1:end - 1 if closed else end]


def texts(source: str, names: Callable[[str], bool]) -> Iterator[Text]:
    """Each text in quotes of the source, in order. `names`: whether a field's name is of the kind that is looked for."""
    around = [_Open()]
    last, till = "", 0  # the part before, and where it ended
    faces = ""  # the name right before a comparison
    for found in _PART.finditer(source):
        start, end = found.span()
        if found["line"]:  # a statement ends with its line, unless the next goes on with it
            if around[-1].name and not _GOES_ON.match(source, end):
                around[-1].name = around[-1].outside
            continue
        between = source[till:start]
        near = between in ("", "?.")
        before, faced = last if near or not between.strip() else "?", faces  # "?": an operator between them
        last, till, faces = found[0], end, ""
        if found["named"] is not None:
            if found["key"] and found["quote"] and len(around) > 1:
                around.pop()
            name = found["name"] if names(found["name"]) else ""
            if found["sign"] in ("==", "==="):
                last, faces = "==", name
                continue
            if ":" not in found["sign"] or before != "?":
                last, around[-1].name = found["sign"], name
                continue
            last = "?"
            if found["quote"] not in ("'", '"'):
                continue
            end = found.end("name") + 1  # a ? "x" : "y" : a value, no name
        here = around[-1]
        if found["open"] == "{":
            around.append(_Open(here.says_how))
        elif found["open"]:
            index = found["open"] == "[" and near and (before[-1:].isalnum() or before[-1:] in tuple("_$)]\"'"))
            how = index or before == "in" or found["open"] == "(" and near and before in _SAYS_HOW
            around.append(_Open(here.says_how or how, here.name, here.name))
        elif found["close"]:
            if len(around) > 1:
                around.pop()
            if found["close"] == "}":
                around[-1].name = around[-1].outside
        elif found["ends"]:
            here.name = here.outside
        elif (found["text"] or found["named"]) and end - start > 2:  # and not empty
            name = "" if here.says_how else here.name
            given = not here.says_how
            if before in _COMPARES or _COMPARED.match(source, end):
                name, given = faced, bool(faced)
            yield Text(start, end, _said(source, start, end), source[start], name, given)
