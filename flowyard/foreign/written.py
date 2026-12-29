# SPDX-License-Identifier: AGPL-3.0-or-later
"""An expression of n8n (javascript.py) as one of Flowyard's (Jinja in the sandbox; flowyard/engine/expressions.py), which gives what
JavaScript gives there: a text makes a text of whatever it is added to, a number may be written as a text, == takes 5 and "5" for
the same, === null is nothing alone. What cannot be told from the expression itself is asked of the value while it runs (the
filters number, text and fromjson, the test alike), so it is right or it stops the run. Where neither is so, NotRead: the
expression stays for a person to finish, and the step's note says so."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from ..engine.expressions import MAX_LETTERS
from ..engine.numbers import NUMBER as WRITES_A_NUMBER
from .javascript import At, Called, Choice, Field, Literal, Many, Missing, Named, NotRead, Pair, Row, Signed, Way, read
from .texts import Texts, path_of, quoted, unescaped

# How tightly a part holds together: one that holds less than its place asks stands in brackets
CHOICE, OR, AND, NOT, COMPARED, ADDED, JOINED, TIMES, POWER, SIGNED, TESTED, FILTERED, WHOLE = range(1, 14)
# What a part gives, as far as the expression says it. COUNT: a whole number from 0 on; RECKONED: one that may be 5.0 where there it is 5;
# REST: what is left after dividing, which is another number here when what was divided is below zero
ANY, TEXT, COUNT, NUMBER, RECKONED, REST, YES_NO, LIST, OBJECT, MOMENT, NOTHING = (
    "any", "text", "count", "number", "reckoned", "rest", "yes or no", "list", "object", "moment", "nothing")
NUMBERS = (COUNT, NUMBER, RECKONED)
UNKNOWN = (ANY, TEXT)  # a text may write a number
FILES = {"fileName": "name", "mimeType": "mime", "fileSize": "size"}
_NOT_KNOWN = object()


@dataclass(frozen=True)
class Written:
    """A part of an expression as Flowyard has it. `says`: the value itself, where it stands in the expression; `parts`: what a text was
    put together of; `added`: a sum nobody knows the kind of."""
    text: str
    holds: int = WHOLE
    kind: str = ANY
    says: Any = _NOT_KNOWN
    parts: tuple[Written, ...] = ()
    added: bool = False

    def at_least(self, holds: int) -> str:
        return self.text if self.holds >= holds else f"({self.text})"

    def through(self, name: str, kind: str) -> Written:
        """Behind a filter."""
        return Written(f"{self.at_least(FILTERED)}|{name}", FILTERED, kind)

    def called(self, method: str, kind: str, *given: str) -> Written:
        return Written(f"{self.at_least(WHOLE)}.{method}({', '.join(given)})", WHOLE, kind)


def _literal(value: Any) -> Written:
    if value is None:
        return Written("none", kind=NOTHING, says=None)
    if isinstance(value, bool):
        return Written("true" if value else "false", kind=YES_NO, says=value)
    if isinstance(value, str):
        return Written(quoted(value), kind=TEXT, says=value)
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e21:
        value = int(value)
    if value < 0:
        return Written(repr(value), SIGNED, NUMBER, value)
    return Written(repr(value), kind=COUNT if isinstance(value, int) else NUMBER, says=value)


def _known(one: Written, *kinds: str) -> Written:
    if one.kind not in kinds:
        raise NotRead
    return one


def _number(one: Written) -> Written:
    """What counts as a number there: one, a text that writes one, yes and no."""
    if one.kind in NUMBERS:
        return one
    if one.kind == YES_NO:
        return one.through("int", COUNT)
    if isinstance(one.says, str):
        written = one.says.strip()
        if not WRITES_A_NUMBER.fullmatch(written):
            raise NotRead
        return _literal(float(written) if set(written) & set(".eE") else int(written))
    return _known(one, *UNKNOWN).through("number", NUMBER)


def as_text(one: Written) -> Written:
    """What stands for it in a text: a whole number without .0, true, nothing for nothing."""
    if one.kind == REST:
        raise NotRead
    return one if one.kind == TEXT else one.through("text", TEXT)


def joined(parts: list[Written]) -> Written:
    """A text put together. A number as it is written needs nothing to stand in one."""
    parts = [part for one in parts for part in (one.parts or (one,))]
    there = [one for one in parts if one.says != ""]
    if len(there) < 2:
        return as_text(there[0]) if there else _literal("")
    texts = [one if one.kind in (COUNT, NUMBER) else as_text(one) for one in there]
    return Written(" ~ ".join(one.at_least(TIMES) for one in texts), JOINED, TEXT, parts=tuple(there))


def _sum(parts: list[Written]) -> Written:
    """JavaScript's +, from the left: numbers until the first text, which makes a text of all."""
    made = parts[0]
    for one in parts[1:]:
        if REST in (made.kind, one.kind):
            raise NotRead
        if TEXT in (made.kind, one.kind):
            made = joined([made, one])
            continue
        if made.kind in NUMBERS and one.kind in NUMBERS:
            kind = COUNT if made.kind == one.kind == COUNT else RECKONED
        elif {made.kind, one.kind} <= {ANY, *NUMBERS}:
            kind = ANY
        else:
            raise NotRead
        made = Written(f"{made.at_least(ADDED)} + {one.at_least(JOINED)}", ADDED, kind, added=kind == ANY)
    return made


def _reckoned(sign: str, left: Written, right: Written) -> Written:
    left, right = _number(left), _number(right)
    whole = left.kind == right.kind == COUNT
    holds, kind = {"-": (ADDED, RECKONED), "*": (TIMES, COUNT if whole else RECKONED), "/": (TIMES, RECKONED), "%": (TIMES, COUNT if whole else REST),
                   "**": (POWER, COUNT if whole else RECKONED)}[sign]
    if sign == "%" and not (right.kind == COUNT and right.says):
        raise NotRead
    return Written(f"{left.at_least(holds)} {sign} {right.at_least(holds + 1)}", holds, kind)


def _compared(sign: str, left: Written, right: Written) -> Written:
    """< and the like: beside a number the other is one too; two that nobody knows are asked as they are."""
    if left.kind in NUMBERS or right.kind in NUMBERS:
        left, right = _number(left), _number(right)
    elif not {left.kind, right.kind} <= {ANY, TEXT, MOMENT}:
        raise NotRead
    return Written(f"{left.at_least(ADDED)} {sign} {right.at_least(ADDED)}", COMPARED, YES_NO)


def _equal(sign: str, left: Written, right: Written) -> Written:
    if left.kind == NOTHING or left.kind != REST and right.kind != NOTHING and left.says is not _NOT_KNOWN and right.says is _NOT_KNOWN:
        left, right = right, left  # what stands in the expression goes behind
    no, strict = "not " if sign[0] == "!" else "", len(sign) == 3
    if right.kind == NOTHING:
        if strict and right.says is not None:
            return Written(f"{left.at_least(FILTERED)} is {'' if no else 'not '}defined", TESTED, YES_NO)
        asked = left if strict else left.through("default(none)", ANY)
        return Written(f"{asked.at_least(FILTERED)} is {no}none", TESTED, YES_NO)
    if REST in (left.kind, right.kind) and not (right.kind == COUNT and right.says == 0):  # what is left is nothing below zero too
        raise NotRead
    if {left.kind, right.kind} & {LIST, OBJECT}:  # there only the very same one is equal
        raise NotRead
    if strict or left.kind == right.kind == TEXT or left.kind in (*NUMBERS, REST) and right.kind in NUMBERS:
        return Written(f"{left.at_least(ADDED)} {sign[:2]} {right.at_least(ADDED)}", COMPARED, YES_NO)
    return Written(f"{left.at_least(FILTERED)} is {no}alike {right.at_least(WHOLE)}", TESTED, YES_NO)


def _asked(one: Written) -> Written:
    """What is asked whether it is there: an object always is, there also an empty one."""
    if one.kind in (LIST, OBJECT, MOMENT):
        raise NotRead
    return one


# --- another step, the item -------------------------------------------------------------------------------------------

def _here(reader: str, kind: str = OBJECT) -> Written:
    return Written(reader, kind=kind)


def _items(all_of_them: str, its_own: str, steps: tuple[Any, ...]) -> tuple[Written, int]:
    """(an item of a step, or of the input, how many of the steps say which): .item.json, .first().json, .all()[2].json."""
    match steps:
        case (Field("item"), Field("json"), *_):
            return _here(its_own), 2
        case (Field("first" | "last" as which), Called(()), Field("json"), *_):
            return _here(f"{all_of_them}[{0 if which == 'first' else -1}]"), 3
        case (Field("all"), Called(()), At(Literal(int(number))), Field("json"), *_) if 0 <= number < 10**6 and number is not True:
            return _here(f"{all_of_them}[{number}]"), 4
        case (Field("all"), Called(()), Field("length"), *_):
            return Written(f"{all_of_them}|length", FILTERED, COUNT), 3
    raise NotRead


def _file(steps: tuple[Any, ...]) -> tuple[Written, int]:
    """A file of the item, or what is known of it: its name, its kind, its size."""
    match steps:
        case ():
            return _here("binary"), 0
        case (Field(name) | At(Literal(str(name))), *rest):
            file = "binary" + path_of([name], quoted)
            if not rest:
                return _here(file), 1
            if isinstance(rest[0], Field) and rest[0].name in FILES:
                return _here(f"{file}.{FILES[rest[0].name]}", ANY), 2
    raise NotRead


def _start(name: str, steps: tuple[Any, ...]) -> tuple[Written, int]:
    """(what a way begins with, how many of its steps belong to it)."""
    match name, steps:
        case "$json", _:
            return _here("json"), 0
        case "$", (Called((Literal(str(step)),)), *rest):
            found, taken = _items(f"steps[{quoted(step)}]", f"origin[{quoted(step)}]", tuple(rest))
            return found, taken + 1
        case "$node", (At(Literal(str(step))) | Field(step), Field("json"), *_):
            return _here(f"origin[{quoted(step)}]"), 2
        case "$input", _:
            return _items("items", "json", steps)
        case "$binary", _:
            return _file(steps)
        case "$now", ():
            return _here("now", MOMENT), 0
        case "$itemIndex", _:
            return _here("index", COUNT), 0
        case ("$execution", (Field("id"), *_)) | ("$workflow", (Field("id" | "name"), *_)):
            return _here(f"{name[1:]}.{steps[0].name}", ANY), 1
    raise NotRead


# --- methods and functions ----------------------------------------------------------------------------------------------

def _count(one: Written, most: int = 10**6) -> int:
    """A whole number from 0 on that stands in the expression."""
    if one.kind != COUNT or not isinstance(one.says, int) or one.says > most:
        raise NotRead
    return one.says


def _cut(one: Written, given: list[Written]) -> Written:
    """slice: from a place to another, from the end when it is below zero."""
    if not 1 <= len(given) <= 2 or any(not isinstance(place.says, int) or isinstance(place.says, bool) for place in given):
        raise NotRead
    return _slice(one, *(place.says for place in given))


def _slice(one: Written, start: int, end: int | str = "") -> Written:
    return Written(f"{_known(one, ANY, TEXT, LIST).at_least(WHOLE)}[{start}:{end}]", kind=one.kind)


def _substring(one: Written, given: list[Written]) -> Written:
    if not 1 <= len(given) <= 2:
        raise NotRead
    return replace(_slice(_known(one, *UNKNOWN), *sorted(map(_count, given))), kind=TEXT)


def _split(one: Written, given: list[Written]) -> Written:
    if len(given) != 1 or given[0].says == "" or given[0].kind not in UNKNOWN:
        raise NotRead
    return _known(one, *UNKNOWN).called("split", LIST, given[0].text)


def _includes(one: Written, given: list[Written]) -> Written:
    if len(given) != 1 or given[0].kind in (REST, NOTHING):
        raise NotRead
    return Written(f"{given[0].at_least(ADDED)} in {_known(one, ANY, TEXT, LIST).at_least(ADDED)}", COMPARED, YES_NO)


def _replaced(one: Written, given: list[Written], every: bool) -> Written:
    if len(given) != 2 or given[0].kind != TEXT or not given[0].says or isinstance(given[1].says, str) and "$" in given[1].says:
        raise NotRead
    return _known(one, *UNKNOWN).called("replace", TEXT, given[0].text, as_text(given[1]).text, *([] if every else ["1"]))


def _list_as_text(one: Written, given: list[Written]) -> Written:
    if len(given) > 1 or given and given[0].kind not in UNKNOWN:
        raise NotRead
    return _known(one, ANY, LIST).through(f'map("text")|join({given[0].text if given else quoted(",")})', TEXT)


def _with_decimals(one: Written, given: list[Written]) -> Written:
    if len(given) > 1:
        raise NotRead
    return _known(one, *NUMBERS, *UNKNOWN).through(f"decimals({_count(given[0], 100) if given else 0})", TEXT)


def _padded(method: str) -> Callable[[Written, list[Written]], Written]:
    def made(one: Written, given: list[Written]) -> Written:
        filled = given[1].says if len(given) == 2 else " "
        if not 1 <= len(given) <= 2 or not isinstance(filled, str) or len(filled) != 1:
            raise NotRead
        return _known(one, *UNKNOWN).called(method, TEXT, str(_count(given[0], 1000)), quoted(filled))
    return made


def _plain(method: str) -> Callable[[Written, list[Written]], Written]:
    """A method of a text that takes nothing."""
    return _nothing_given(lambda one: _known(one, *UNKNOWN).called(method, TEXT))


def _of_ends(method: str) -> Callable[[Written, list[Written]], Written]:
    def made(one: Written, given: list[Written]) -> Written:
        if len(given) != 1 or given[0].kind not in UNKNOWN:
            raise NotRead
        return _known(one, *UNKNOWN).called(method, YES_NO, given[0].text)
    return made


def _found_at(method: str, there: str) -> Callable[[Written, list[Written]], Written]:
    """indexOf: of a text its method here; what may be a list is asked by the name it has there (engine/habits.py)."""
    def made(one: Written, given: list[Written]) -> Written:
        if len(given) != 1 or given[0].kind not in (UNKNOWN if one.kind == TEXT else (*UNKNOWN, COUNT, NUMBER)):
            raise NotRead
        return _known(one, ANY, TEXT, LIST).called(method if one.kind == TEXT else there, NUMBER, given[0].text)
    return made


def _end_of(there: str, filter_: str) -> Callable[[Written, list[Written]], Written]:
    """The first or the last element. What may be no list is asked by the name there, which stops at a text as it does there."""
    return _nothing_given(lambda one: one.through(filter_, ANY) if one.kind == LIST else _known(one, ANY).called(there, ANY))


def _element(one: Written, given: list[Written]) -> Written:
    """at: from the end when it is below zero, nothing when there is none."""
    if len(given) != 1 or not isinstance(place := given[0].says, int) or isinstance(place, bool):
        raise NotRead
    return Written(f"{one.at_least(WHOLE)}[{place}]") if one.kind in (LIST, TEXT) else _known(one, ANY).called("at", ANY, str(place))


def _letter(one: Written, given: list[Written]) -> Written:
    if len(given) != 1:
        raise NotRead
    return _known(one, *UNKNOWN).called("charAt", TEXT, str(_count(given[0])))


def _put_together(one: Written, given: list[Written]) -> Written:
    """concat of a text or of a list."""
    if one.kind == TEXT:
        return joined([one, *given])
    if any(more.kind == REST for more in given):
        raise NotRead
    return _known(one, ANY, LIST).called("concat", one.kind, *(more.text for more in given))


def _nothing_given(change: Callable[[Written], Written]) -> Callable[[Written, list[Written]], Written]:
    def made(one: Written, given: list[Written]) -> Written:
        if given:
            raise NotRead
        return change(one)
    return made


METHODS: dict[str, Callable[[Written, list[Written]], Written]] = {
    "toLowerCase": _plain("lower"), "toUpperCase": _plain("upper"), "trim": _plain("strip"), "startsWith": _of_ends("startswith"),
    "endsWith": _of_ends("endswith"), "split": _split, "includes": _includes, "indexOf": _found_at("find", "indexOf"),
    "lastIndexOf": lambda one, given: _found_at("rfind", "lastIndexOf")(_known(one, *UNKNOWN), given), "slice": _cut, "substring": _substring,
    "trimStart": _plain("lstrip"), "trimEnd": _plain("rstrip"), "charAt": _letter, "at": _element, "concat": _put_together,
    "pop": _end_of("pop", "last"), "shift": _end_of("shift", "first"), "last": _end_of("last", "last"), "first": _end_of("first", "first"),
    "reverse": _nothing_given(lambda one: Written(f"{one.at_least(WHOLE)}[::-1]", kind=LIST) if one.kind == LIST else _known(one, ANY).called("reverse", LIST)),
    "replace": lambda one, given: _replaced(one, given, False), "replaceAll": lambda one, given: _replaced(one, given, True),
    "join": _list_as_text, "toFixed": _with_decimals, "toString": _nothing_given(as_text), "padStart": _padded("rjust"), "padEnd": _padded("ljust")}


def _rounded(how: str) -> Callable[[list[Written]], Written]:
    def made(given: list[Written]) -> Written:
        one = _number(*given)
        if one.kind == COUNT:
            return one
        if how == "half":  # half of one goes up, there also below zero
            one = Written(f"{one.at_least(ADDED)} + 0.5", ADDED)
        return one.through(f'round(0, "{"ceil" if how == "ceil" else "floor"}")|int', NUMBER)
    return made


def _of_all(name: str) -> Callable[[list[Written]], Written]:
    def made(given: list[Written]) -> Written:
        if not given:
            raise NotRead
        return Written(f"[{', '.join(_number(one).text for one in given)}]|{name}", FILTERED, RECKONED)
    return made


def _whole_number(given: list[Written]) -> Written:
    if len(given) == 2 and given[1].says == 10:
        given = given[:1]
    return _number(*given).through("int", NUMBER)


def _as_json(given: list[Written]) -> Written:
    if len(given) == 3 and given[1].kind == NOTHING:
        return given[0].through(f"stringify({_count(given[2], 8)})", TEXT)
    [one] = given
    return one.through("stringify", TEXT)


def _in_an_address(given: list[Written]) -> Written:
    [one] = given
    return as_text(one).through('urlencode|replace("/", "%2F")', TEXT)


def _only(change: Callable[[Written], Written]) -> Callable[[list[Written]], Written]:
    def made(given: list[Written]) -> Written:
        [one] = given
        return change(one)
    return made


FUNCTIONS: dict[tuple[str, ...], Callable[[list[Written]], Written]] = {
    ("Math", "round"): _rounded("half"), ("Math", "floor"): _rounded("floor"), ("Math", "ceil"): _rounded("ceil"),
    ("Math", "abs"): _only(lambda one: _number(one).through("abs", RECKONED)), ("Math", "max"): _of_all("max"), ("Math", "min"): _of_all("min"),
    ("JSON", "stringify"): _as_json, ("JSON", "parse"): _only(lambda one: one.through("fromjson", ANY)),
    ("Object", "keys"): _only(lambda one: _known(one, ANY, OBJECT).through("list", LIST)),
    ("Number",): _only(_number), ("parseFloat",): _only(_number), ("parseInt",): _whole_number, ("String",): _only(as_text),
    ("Boolean",): _only(lambda one: Written(f"not not {_asked(one).at_least(NOT)}", NOT, YES_NO)), ("encodeURIComponent",): _in_an_address}


# --- the tree -----------------------------------------------------------------------------------------------------------

def _way(node: Way) -> Written:
    steps = node.steps
    if not isinstance(node.start, str):
        one, taken = _write(node.start), 0
    elif steps and (make := FUNCTIONS.get((node.start,))) and isinstance(steps[0], Called):
        one, taken = make([*map(_write, steps[0].given)]), 1
    elif len(steps) > 1 and isinstance(steps[0], Field) and (make := FUNCTIONS.get((node.start, steps[0].name))) and isinstance(steps[1], Called):
        one, taken = make([*map(_write, steps[1].given)]), 2
    else:
        one, taken = _start(node.start, steps)
    while taken < len(steps):
        step, behind = steps[taken], steps[taken + 1] if taken + 1 < len(steps) else None
        if isinstance(step, Field) and isinstance(behind, Called):
            if (method := METHODS.get(step.name)) is None:
                raise NotRead
            one, taken = method(one, [*map(_write, behind.given)]), taken + 2
        else:
            one, taken = _further(one, step), taken + 1
    return one


def _further(one: Written, step: Any) -> Written:
    """A field of it, or an element."""
    match step:
        case Field("length"):
            return _known(one, ANY, TEXT, LIST).through("length", COUNT)
        case Field(name) | At(Literal(str(name))):
            _known(one, ANY, OBJECT)
            return Written(one.at_least(WHOLE) + path_of([name], quoted))
        case At(place):
            which = _write(place)
            if which.kind != COUNT:  # below zero there is none there, here it counts from the end
                raise NotRead
            return Written(f"{_known(one, ANY, LIST).at_least(WHOLE)}[{which.text}]")
    raise NotRead


def _row(node: Row) -> Written:
    parts = [*map(_write, node.parts)]
    if node.sign == "+":
        return _sum(parts)
    word, holds = ("and", AND) if node.sign == "&&" else ("or", OR)
    for one in parts[:-1]:
        _asked(one)
    kinds = {one.kind for one in parts}
    if REST in kinds:
        raise NotRead
    return Written(f" {word} ".join(one.at_least(holds + 1) for one in parts), holds, kinds.pop() if len(kinds) == 1 else ANY)


def _choice(node: Choice) -> Written:
    asked, yes, no = map(_write, (node.condition, node.yes, node.no))
    if REST in (yes.kind, no.kind):
        raise NotRead
    kind = yes.kind if yes.kind == no.kind else RECKONED if {yes.kind, no.kind} <= {*NUMBERS} else ANY
    return Written(f"{yes.at_least(OR)} if {_asked(asked).at_least(OR)} else {no.text}", CHOICE, kind)


def _signed(node: Signed) -> Written:
    one = _write(node.one)
    if node.sign == "!":
        return Written(f"not {_asked(one).at_least(NOT)}", NOT, YES_NO)
    one = _number(one)
    if node.sign == "+":
        return one
    if one.says is not _NOT_KNOWN:
        return _literal(-one.says)
    return Written(f"-{one.at_least(WHOLE)}", SIGNED, NUMBER if one.kind != RECKONED else RECKONED)


def _pair(node: Pair) -> Written:
    left, right = _write(node.left), _write(node.right)
    if node.sign == "??":
        return Written(f"{right.at_least(OR)} if {left.at_least(FILTERED)}|default(none) is none else {left.text}", CHOICE,
                       left.kind if left.kind == right.kind else ANY)
    if node.sign in ("==", "!=", "===", "!=="):
        return _equal(node.sign, left, right)
    return (_compared if node.sign in ("<", ">", "<=", ">=") else _reckoned)(node.sign, left, right)


def _object(node: Named) -> Written:
    pairs = [f"{_write(name).text}: {_write(value).text}" for name, value in node.pairs]
    made = "{" + ", ".join(pairs) + "}"
    return Written(made[:-1] + " }" if made.endswith("}}") else made, kind=OBJECT)  # two braces would end the expression


def _write(node: Any) -> Written:
    match node:
        case Literal(value):
            return _literal(value)
        case Missing():
            return Written("none", kind=NOTHING)
        case Way():
            return _way(node)
        case Row():
            return _row(node)
        case Pair():
            return _pair(node)
        case Signed():
            return _signed(node)
        case Choice():
            return _choice(node)
        case Many(parts):
            return Written("[" + ", ".join(_write(one).text for one in parts) + "]", kind=LIST)
    return _object(node)


def unwrapped(node: Any) -> Any:
    """What JSON.stringify writes, where its JSON is read again at once."""
    match node:
        case Way("JSON", (Field("stringify"), Called((value, *_)))):
            return value
    return node


def write(node: Any) -> Written:
    """The tree of an expression as Flowyard has it; NotRead where it has none."""
    try:
        found = _write(node)
    except (ValueError, TypeError):  # so many values as a function takes, no others
        raise NotRead from None
    if found.kind == REST or len(found.text) > MAX_LETTERS:
        raise NotRead
    return found


def tree(source: str) -> Any:
    """What stands in {{ }} there, taken apart; NotRead for more than an expression here may have."""
    if len(source) > MAX_LETTERS:
        raise NotRead
    return read(source)


def written(source: str) -> Written:
    return write(tree(source))


# --- what is left of JavaScript ---------------------------------------------------------------------------------------------

_NAME = r"""(?P<quote>['"])(?P<name>(?:\\.|(?!(?P=quote))[^\\])*)(?P=quote)"""  # of a step; a \\ is read in one way only
_STEP = r"\$\(\s*" + _NAME + r"\s*\)\s*\.\s*"
# the data in an expression, by their names there and here; another step before the texts in quotes are held, the rest never in one
_STEPS = ((re.compile(_STEP + r"item\s*\.\s*json"), "origin[{name}]"), (re.compile(_STEP + r"first\(\s*\)\s*\.\s*json"), "steps[{name}][0]"),
          (re.compile(_STEP + r"last\(\s*\)\s*\.\s*json"), "steps[{name}][-1]"), (re.compile(_STEP + r"all\(\s*\)"), "steps[{name}]"),
          (re.compile(r"\$node\s*\[\s*" + _NAME + r"\s*\]\s*\.\s*json"), "origin[{name}]"))
_DATA = ((re.compile(r"\$input\s*\.\s*item\s*\.\s*json"), "json"), (re.compile(r"\$input\s*\.\s*first\(\s*\)\s*\.\s*json"), "items[0]"),
         (re.compile(r"\$input\s*\.\s*all\(\s*\)"), "items"), (re.compile(r"\$json\b"), "json"), (re.compile(r"\$binary\b"), "binary"),
         (re.compile(r"\$itemIndex\b"), "index"))


def left_over(source: str) -> str:
    """An expression nobody here can write, for a person to finish: the data in it by their names here, all else as it is there."""
    for pattern, reader in _STEPS:
        source = pattern.sub(lambda found, reader=reader: reader.format(name=quoted(unescaped(found["name"]))), source)
    texts = Texts()
    code = texts.out_of(source)
    for pattern, reader in _DATA:
        code = pattern.sub(reader, code)
    return texts.back_into(code)
