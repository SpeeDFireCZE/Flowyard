# SPDX-License-Identifier: AGPL-3.0-or-later
"""The texts of a file from n8n (plan 79): what stands in their {{ }}, and the texts in quotes inside one.

A file is anybody's, and Python's `re` holds the whole server while it matches: every pattern here takes time with the length of
its text. Eighty thousand braces kept everybody waiting for half a minute, sixty backslashes for ever (audit of
24. 12. 2026)."""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from typing import Any

# A text in quotes, as written; one whose end is missing reaches to the end of its source
QUOTED = re.compile(r"""'(?:[^'\\]|\\.)*(?:'|\\?\Z)|"(?:[^"\\]|\\.)*(?:"|\\?\Z)""", re.DOTALL)
MARK = re.compile("\x00([0-9]+)\x00")  # in place of a {{ }} while the text around it is looked at
HELD = re.compile(r'"([0-9]+)"')  # one of them while it is held (Texts)
_ESCAPED = re.compile(r"\\(?:u\{0{0,20}([0-9A-Fa-f]{1,6})\}|u([0-9A-Fa-f]{4})|x([0-9A-Fa-f]{2})|(\r\n|.))", re.DOTALL)
_SIGNS = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": "\0", "\n": "", "\r\n": "", "\u2028": "", "\u2029": ""}


def _meant(sign: re.Match[str]) -> str:
    if code := sign[1] or sign[2] or sign[3]:
        return chr(number) if (number := int(code, 16)) <= 0x10FFFF else "\ufffd"
    return _SIGNS.get(sign[4], sign[4])


def unescaped(text: str) -> str:
    """What a text says between its quotes: the backslash of 'Joe\\'s list' is JavaScript's, no part of it."""
    if "\\" not in text:
        return text
    # two halves of a sign beyond the first 65 536 are one; a half alone is none
    return _ESCAPED.sub(_meant, text).encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def quoted(text: str) -> str:
    """A text as an expression here has it; two braces side by side would end or begin one."""
    return json.dumps(text, ensure_ascii=False).replace("{{", "{\\u007b").replace("}}", "}\\u007d")


class Texts:
    """The texts in quotes of an expression, each held as its number ("0") while the rest is looked at: 'a && b' is a text, not
    two conditions, and 'application/json' is no json."""

    def __init__(self) -> None:
        self.held: list[str] = []  # as written, with their quotes

    def hold(self, text: str) -> str:
        self.held.append(text)
        return f'"{len(self.held) - 1}"'

    def out_of(self, source: str) -> str:
        return QUOTED.sub(lambda match: self.hold(match[0]), source)

    def said(self, held: str) -> str:
        """What the text held as this number says: "0", or 0 alone."""
        return unescaped(self.held[int(held.strip('"'))][1:-1])

    def back_into(self, code: str) -> str:
        return HELD.sub(lambda match: self.held[int(match[1])], code)


def path_of(names: Iterable[str | int], quote: Callable[[str], str] = quoted) -> str:
    """The way from an item to a field of it, as an expression writes it: .customer["first name"], .to[0].address."""
    made = []
    for name in names:
        if isinstance(name, int):
            made.append(f"[{name}]")
        elif name.isidentifier():
            made.append(f".{name}")
        else:
            made.append(f"[{quote(name)}]")
    return "".join(made)


def over_texts(value: Any, change: Callable[[str], Any], *, keys: bool = False) -> Any:
    """JSON data with each of its texts changed, with `keys` those too."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, dict):
        return {change(key) if keys else key: over_texts(one, change, keys=keys) for key, one in value.items()}
    if isinstance(value, list):
        return [over_texts(one, change, keys=keys) for one in value]
    return value


def in_blocks(text: str, change: Callable[[str], str], between: Callable[[str], str] = str) -> str:
    """The text with what stands in each of its {{ }} changed, and what is `between` them."""
    made, at = [], 0
    while (start := text.find("{{", at)) >= 0 and (end := text.find("}}", start + 2)) >= 0:
        made += [between(text[at:start]), change(text[start + 2:end])]
        at = end + 2
    return "".join([*made, between(text[at:])])


def marked(text: str, change: Callable[[str], str] = str) -> tuple[str, Callable[[str], str]]:
    """(the text with a MARK in place of each of its {{ }}, what puts them back, as `change` has them, into it or a part of it)."""
    blocks: list[str] = []

    def mark(source: str) -> str:
        blocks.append("{{" + change(source) + "}}")
        return f"\x00{len(blocks) - 1}\x00"

    plain = in_blocks(text.replace("\x00", ""), mark)  # no mark comes from the text itself
    return plain, lambda part: MARK.sub(lambda match: blocks[int(match[1])], part)


_OPENS = re.compile(r"\{[{%#]")


def as_words(text: str) -> str:
    """A text that is no expression, as one here says it: what would open one stands in quotes."""
    return _OPENS.sub(lambda opens: '{{ "' + opens[0] + '" }}', text)
