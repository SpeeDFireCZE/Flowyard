# SPDX-License-Identifier: AGPL-3.0-or-later
"""What looks the same is the same (plan 95; the owner, 29. 12. 2026): a command printed "exists" with the end of a line behind it, Switch
waited for "exists", and nobody saw why nothing fitted. What a step reads as a text comes without what nobody sees around it
(trimmed()), and the steps and the expressions that compare values take them as they look. A regular expression and `==` see a text as
it is."""
from __future__ import annotations

import functools
import re
import unicodedata
from typing import Any

from .numbers import number
from .plain import written_number

SPACES = "\u00a0\u202f\u2007\u2009"  # no-break, of a number as people write it, of a figure, thin: each looks as a space does
MOST_ACCENTED = 1000  # letters of a text whose accents are put to them, a name or a sentence: of megabytes it took seconds, and nobody else went on
MOST_IN_ONE = 4  # signs that may be one letter
# What nobody sees before and behind a text. A tab is none of it: it stands between the cells of a table
BLANKS = "".join(one for one in map(chr, range(0x3001)) if one.isspace() and one != "\t")
EMPTY_LINES = re.compile(rf"(?:[{re.escape(BLANKS.replace(chr(10), ''))}]*+\n)++")


_composed = functools.lru_cache(maxsize=1024)(functools.partial(unicodedata.normalize, "NFC"))


def shaped(text: str) -> str:
    """The text with its spaces, the ends of its lines and its letters written in one way: a name of a file made on a Mac has the
    accent of a letter apart from it."""
    if not text.isascii():
        if len(text) <= MOST_ACCENTED:
            text = _composed(text)
        for space in SPACES:
            text = text.replace(space, " ")
    return text.replace("\r\n", "\n")


def as_seen(text: str) -> str:
    """The same without the blanks and the ends of lines around it: what two texts have in common that look the same in a step's window."""
    return shaped(text).strip()


def look_alike(one: str, other: str) -> bool:
    """Whether the two look the same."""
    one, other = one.strip(), other.strip()
    if one == other:
        return True
    shorter, longer = sorted((len(one), len(other)))
    return longer <= MOST_IN_ONE * shorter and as_seen(one) == as_seen(other)


def is_blank(value: Any) -> bool:
    """Whether it is a text with nothing to see in it: as good as an empty one."""
    return isinstance(value, str) and not value.strip()


def trimmed(value: Any) -> Any:
    """What was printed, answered or sent as a text, without the blanks and the ends of lines around it. The first of more lines keeps its
    indentation: it is the head of a table. What is no text, such as the JSON of an answer, stays as it is."""
    if not isinstance(value, str):
        return value
    text = value.rstrip(BLANKS)
    alone = text.lstrip(BLANKS)
    if "\n" not in alone:
        return alone
    empty = EMPTY_LINES.match(text)
    return text[empty.end():] if empty else text


def truth(value: Any) -> bool | None:
    """Yes or no, or the text of either; None for anything else."""
    if isinstance(value, str):
        said = value.strip()
        return {"true": True, "false": False}.get(said.lower()) if len(said) <= 5 else None
    return value if isinstance(value, bool) else None


def common(value: Any) -> Any:
    """The value as all those have it that are one with it where items are paired, counted or left out by a value: 42 for "42" and yes
    for "true"; but "007" is not "7", nor "12E3" 12000, nor a version "1.0" another one, "1"."""
    if isinstance(value, dict):
        return {name: common(one) for name, one in value.items()}
    if isinstance(value, (list, tuple)):
        return [common(one) for one in value]
    if (said := truth(value)) is not None:
        return said
    found = number(value)
    if isinstance(value, str) and found is not None and value.strip() != (written_number(found) if isinstance(found, float) else str(found)):
        found = None
    if found is not None:
        return int(found) if isinstance(found, float) and found.is_integer() else found
    return as_seen(value) if isinstance(value, str) else value
