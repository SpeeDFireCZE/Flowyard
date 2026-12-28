# SPDX-License-Identifier: AGPL-3.0-or-later
"""An expression of JavaScript taken apart, as far as those of n8n have a counterpart here (written.py): values, the ways to them,
calls, signs, a choice, lists and objects. Anything else in one (a function, an assignment, a regular expression) is
NotRead: nobody guesses what it means.

A file is anybody's: it is read once from left to right, in time with the length of the text and never deeper than MOST_DEEP."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .texts import unescaped

MOST_DEEP = 60  # brackets, signs and choices one in another
MOST_BESIDE = 300  # signs one behind the other: here each is a step deeper
_TOKEN = re.compile(r"""\s*(?:
    (?P<number>0[xX][0-9a-fA-F]{1,16}|(?:[0-9]{1,300}(?:\.[0-9]{0,300})?|\.[0-9]{1,300})(?:[eE][+-]?[0-9]{1,3})?)(?![\w$.])
    |(?P<text>"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')
    |(?P<name>(?:[^\W\d]|\$)[\w$]*)
    |(?P<sign>[!=]==?|\*\*|=>|\?\.(?![0-9])|\?\?|&&|\|\||<=|>=|\+\+|--|[-+*/%<>!?:,.()\[\]{}`=])
    |(?P<end>\Z))""", re.VERBOSE | re.DOTALL)
# how tightly a sign between two values holds them
_HOLDS = {"??": 1, "||": 2, "&&": 3, **dict.fromkeys(("==", "!=", "===", "!=="), 4), **dict.fromkeys(("<", ">", "<=", ">="), 5),
          "+": 6, "-": 6, **dict.fromkeys(("*", "/", "%"), 7), "**": 8}
_IN_A_ROW = ("+", "&&", "||")  # signs whose values stand beside each other, however many there are
_WORDS = {"true": True, "false": False, "null": None}


class NotRead(Exception):
    """This part of JavaScript has no counterpart here."""


@dataclass(frozen=True, slots=True)
class Literal:
    value: str | int | float | bool | None


@dataclass(frozen=True, slots=True)
class Missing:
    """undefined"""


@dataclass(frozen=True, slots=True)
class Field:
    name: str


@dataclass(frozen=True, slots=True)
class At:
    place: Any


@dataclass(frozen=True, slots=True)
class Called:
    given: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class Way:
    """From a value, or from a name, on: .name, [place] and (given), one behind the other."""
    start: Any  # a name as it is written, or a value
    steps: tuple[Field | At | Called, ...]


@dataclass(frozen=True, slots=True)
class Signed:
    sign: str
    one: Any


@dataclass(frozen=True, slots=True)
class Pair:
    sign: str
    left: Any
    right: Any


@dataclass(frozen=True, slots=True)
class Row:
    """a + b + c, a && b && c"""
    sign: str
    parts: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class Choice:
    condition: Any
    yes: Any
    no: Any


@dataclass(frozen=True, slots=True)
class Many:
    parts: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class Named:
    pairs: tuple[tuple[Any, Any], ...]


def _number(written: str) -> int | float:
    if written[:2] in ("0x", "0X"):
        return int(written, 16)
    return int(written) if written.isdigit() else float(written)


class _Reader:
    def __init__(self, text: str) -> None:
        self.text, self.at, self.deep = text, 0, 0
        self.kind, self.said = "", ""  # the token that comes next
        self.go_on()

    def go_on(self) -> None:
        if (found := _TOKEN.match(self.text, self.at)) is None:
            raise NotRead
        self.kind = found.lastgroup or ""
        self.said, self.at = found[self.kind], found.end()

    def comes(self, *signs: str) -> bool:
        return self.kind == "sign" and self.said in signs

    def take(self, *signs: str) -> bool:
        """Whether one of the signs comes next, which is then behind us."""
        if there := self.comes(*signs):
            self.go_on()
        return there

    def want(self, sign: str) -> None:
        if not self.take(sign):
            raise NotRead

    def deeper(self) -> None:
        self.deep += 1
        if self.deep > MOST_DEEP:
            raise NotRead

    def value(self) -> Any:
        """A whole value: up to a comma, a bracket or the end."""
        self.deeper()
        found = self.between(1)
        if self.take("?"):
            yes = self.value()
            self.want(":")
            found = Choice(found, yes, self.value())
        self.deep -= 1
        return found

    def between(self, least: int) -> Any:
        """Values with signs between them that hold at least so tightly."""
        left, beside = self.signed(), 0
        while self.kind == "sign" and (holds := _HOLDS.get(self.said, 0)) >= least:
            sign, beside = self.said, beside + 1
            if beside > MOST_BESIDE:
                raise NotRead
            self.go_on()
            if sign == "**":  # from the right
                if isinstance(left, Signed):  # -2 ** 2 is no expression there
                    raise NotRead
                self.deeper()
                right = self.between(holds)
                self.deep -= 1
            else:
                right = self.between(holds + 1)
            if sign not in _IN_A_ROW:
                left = Pair(sign, left, right)
            elif isinstance(left, Row) and left.sign == sign:
                left = Row(sign, (*left.parts, right))
            else:
                left = Row(sign, (left, right))
        return left

    def signed(self) -> Any:
        if not self.comes("!", "-", "+"):
            return self.way()
        self.deeper()
        sign = self.said
        self.go_on()
        found = Signed(sign, self.signed())
        self.deep -= 1
        return found

    def way(self) -> Any:
        start = self.start()
        steps: list[Field | At | Called] = []
        while True:
            maybe = self.take("?.")  # what is not there gives nothing here too
            if self.take("["):
                steps.append(At(self.value()))
                self.want("]")
            elif self.take("("):
                steps.append(Called(self.listed(")")))
            elif maybe or self.take("."):
                if self.kind != "name":
                    raise NotRead
                steps.append(Field(self.said))
                self.go_on()
            else:
                break
        if isinstance(start, str) or steps:
            return Way(start, tuple(steps))
        return start

    def start(self) -> Any:
        """A value by itself, or the name a way begins with."""
        kind, said = self.kind, self.said
        if kind == "sign" and said == "`":
            return self.template()
        self.go_on()
        if kind == "number":
            return Literal(_number(said))
        if kind == "text":
            return Literal(unescaped(said[1:-1]))
        if kind == "name":
            return Literal(_WORDS[said]) if said in _WORDS else Missing() if said == "undefined" else said
        if said == "(":
            found = self.value()
            self.want(")")
            return found
        if said == "[":
            return Many(self.listed("]"))
        if said == "{":
            return self.named()
        raise NotRead

    def listed(self, end: str) -> tuple[Any, ...]:
        found: list[Any] = []
        while not self.take(end):
            found.append(self.value())
            if not self.comes(end):
                self.want(",")
        return tuple(found)

    def named(self) -> Named:
        pairs = []
        while not self.take("}"):
            if self.take("["):
                name = self.value()
                self.want("]")
            elif self.kind in ("name", "text", "number"):
                name = Literal(unescaped(self.said[1:-1]) if self.kind == "text" else self.said if self.kind == "name" else str(_number(self.said)))
                self.go_on()
            else:
                raise NotRead
            self.want(":")
            pairs.append((name, self.value()))
            if not self.comes("}"):
                self.want(",")
        return Named(tuple(pairs))

    def template(self) -> Row:
        """`a ${b} c`: a text that is added up."""
        parts: list[Any] = []
        while True:
            begin = self.at
            while self.at < len(self.text) and self.text[self.at] != "`" and not self.text.startswith("${", self.at):
                self.at += 2 if self.text[self.at] == "\\" else 1
            parts.append(Literal(unescaped(self.text[begin:self.at])))
            if self.at >= len(self.text):
                raise NotRead
            if self.text[self.at] == "`":
                self.at += 1
                self.go_on()
                return Row("+", (*parts, Literal("")))
            self.at += 2
            self.go_on()
            parts.append(self.value())
            if not self.comes("}"):  # what follows it is text again, no token
                raise NotRead


def read(text: str) -> Any:
    """The expression as a tree; NotRead for one with something in it that has no counterpart here."""
    reader = _Reader(text)
    found = reader.value()
    if reader.kind != "end":
        raise NotRead
    return found
