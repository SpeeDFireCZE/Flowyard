# SPDX-License-Identifier: AGPL-3.0-or-later
"""The filters of expressions (sandbox.py): Jinja's, each counted by what it makes (limits.own), and in their own way those
that make many times what they are given, take long, or were made for HTML pages."""
from __future__ import annotations

import functools
import html
import itertools
import math
import pprint
import re
import shlex
import textwrap
from collections.abc import Iterable, Iterator, Mapping
from decimal import ROUND_HALF_UP, Context, Decimal
from sys import getsizeof
from typing import Any

from jinja2 import ChainableUndefined, Undefined, pass_context, pass_environment, pass_eval_context
from jinja2.filters import make_attrgetter, make_multi_attrgetter, sync_do_join
from jinja2.sandbox import SecurityError

from .. import strict_json
from . import limits
from .limits import MAX_SEQUENCE_RESULT, NEW, charge, estimated_size, own, room
from .plain import METHOD, as_json, each, finalize, listed, stringified, width, written_number

MAX_PAD_WIDTH = 10_000  # of center, ljust, rjust, zfill, indent and a format's widths
MAX_NEEDLE = 1000  # characters looked for from the right, or taken off a text's ends
MAX_COMPARED = 2**28  # letters compared at once: that many times that long a text, a fifth of a second for everybody
MAX_PATH = 100  # characters of the attribute a filter looks at ("a,a,a" are three values of each element)
MAX_WRAPPED = 50_000  # characters of a text wordwrap breaks into lines, or pprint writes
MAX_LINKED = 10_000  # characters of a text urlize looks through: some of its work grows by their square
MAX_SORTED = 200_000  # elements put in order at once
MAX_PRECISION = 300  # decimal places of round
MAX_INDENT = 8  # of tojson
MAX_DECIMALS = 100
ON_A_BILL = Context(prec=MAX_DECIMALS + 30, rounding=ROUND_HALF_UP)
MAX_DIGITS = 4300  # of a number read from text, as Python itself takes them
# Jinja's filters that give what they were given, or a part of it: nothing is made
PICKING = ("abs", "attr", "count", "d", "default", "filesizeformat", "first", "float", "last", "length", "random")
# where each takes its attribute, when it is given without its name
ATTRIBUTE = {"groupby": 0, "join": 1, "map": None, "max": 1, "min": 1, "rejectattr": 0, "selectattr": 0, "sort": 2, "sum": 0,
             "unique": 1}
MAKING = ("reverse", "truncate")  # those that make no more than that
# What `a ~ b`, an attribute that is not called, `a[1:]` and `[a, b]` become (sandbox._Rewritten); no expression can name them
CONCAT, VALUE, PART, MADE = "one text", "a value", "a part", "a list or an object"
WORD = re.compile(r"\w+")
PIECE = 2**20  # letters looked through at once
WHITE = "".join(filter(str.isspace, map(chr, range(0x3001))))  # what split() and splitlines() part a text at


# --- what an operation may make, asked before it is done --------------------------------------------------------------

def check_result(size: int) -> None:
    if size > MAX_SEQUENCE_RESULT:
        raise SecurityError("result is too large")
    room(4 * size)  # a letter takes four bytes at most


def check_width(width: Any) -> None:
    if isinstance(width, int) and not isinstance(width, bool) and abs(width) > MAX_PAD_WIDTH:
        raise SecurityError(f"width {width} is larger than {MAX_PAD_WIDTH}")


def check_short(what: Any, most: int = MAX_NEEDLE) -> None:
    if isinstance(what, str) and len(what) > most:
        raise SecurityError(f"at most {most} characters here")


def check_needle(text: str, what: Any) -> None:
    """Refuse what is looked for from the right, or taken off the ends: each place of the text is compared with all of it."""
    check_short(what)
    if isinstance(what, str) and len(text) * len(what) > MAX_COMPARED:
        raise SecurityError("too much to compare")


def check_cases(text: str) -> None:
    """Room for a text in other letters: any but plain ones are made four bytes wide each on the way."""
    room(len(text) if text.isascii() else 4 * len(text))


def _as_text(value: Any) -> int:
    """The bytes the value takes as Python writes it, at most; refused as soon as it is more than what is left."""
    if isinstance(value, str):
        return getsizeof(value)
    letters, wide, stack = 100, 1, [value]
    for _turn in _turns():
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


def text_of(value: Any) -> str:
    """A value as a plain text; that of a list or an object is asked for before it is made."""
    if isinstance(value, str):
        return str(value)
    if isinstance(value, float):
        return written_number(value)
    room(_as_text(value))
    return own(str(value))


def _widths(field: str) -> int:
    """The numbers in a format's field added up; none of five digits or more."""
    total = number = digits = 0
    for sign in field:
        digits = digits + 1 if sign.isdecimal() else 0
        number = number * 10 + int(sign) if digits > 1 else int(sign) if digits else 0
        total += number if digits else 0
        if digits > 4:
            raise SecurityError("format width or precision is too large")
    return total


def longer(text: str, letters: int) -> None:
    """Refuse a text made longer by so many letters (each as wide as four bytes) when there is no room for it."""
    room(getsizeof(text) + 4 * letters)


def _turns() -> Iterator[int]:
    """For a loop that goes over a text: the time is looked at now and then."""
    for number in itertools.count():
        if not number % 4096:
            charge(0)
        yield number


def str_format(template: str) -> tuple[int, int, bool]:
    """(the fields of a text for str.format, their widths added up, whether one is written as Python writes it), none too
    wide and none inside another; one pass."""
    fields = widths = 0
    at, end = template.find("{"), -1
    for _turn in _turns():
        if at < 0:
            break
        if end < at:  # looked for once for all the fields before it
            end = template.find("}", at)
            end = len(template) if end < 0 else end
        more = template.find("{", at + 1)
        if 0 <= more < end:
            if ":" in template[at:more]:
                raise SecurityError("nested format fields are not allowed")
            at = more
            continue
        fields, widths = fields + 1, widths + _widths(template[at:end])
        at = more
    return fields, widths, "!" in template


def percent_format(template: str) -> tuple[int, int, bool]:
    """The same of a text for `%`, no width given as `*`; one pass."""
    at = fields = widths = 0
    names, quoted = True, False
    for _turn in _turns():
        if (at := template.find("%", at)) < 0:
            break
        at += 1
        if names and template.startswith("(", at):
            end = template.find(")", at)
            names = end >= 0  # no ")" from here on: no later field has a name either
            at = end + 1 if names else at
        start = at
        while at < len(template) and template[at] != "%" and not (template[at].isascii() and template[at].isalpha()):
            at += 1
        if "*" in template[start:at]:
            raise SecurityError("format width or precision is too large")
        quoted = quoted or template[at:at + 1] in ("r", "a")
        fields, widths, at = fields + 1, widths + _widths(template[start:at]), at + 1
    return fields, widths, quoted


def check_format(template: str, found: tuple[int, int, bool], values: Iterable[Any]) -> None:
    fields, widths, quoted = found
    longest = max(map(_as_text, values), default=0) * (10 if quoted else 1)  # "\\U0001f600" of one letter
    room(4 * (len(template) + widths) + fields * longest)


def replace_size(text: str, old: str, new: str, count: Any) -> int:
    hits = text.count(old) if old else len(text) + 1
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        hits = min(hits, count)
    return len(text) + hits * max(len(new) - len(old), 0)


def pieces(text: str, sep: Any = None, maxsplit: Any = -1) -> int:
    """How many pieces text.split(sep, maxsplit) gives at most."""
    found = text.count(sep) if isinstance(sep, str) and sep else sum(map(text.count, WHITE))
    return 1 + (min(found, maxsplit) if isinstance(maxsplit, int) and maxsplit >= 0 else found)


def check_join(separator: str, parts: list[Any]) -> None:
    """Refuse a text of the parts, each as often as it is there, when there is no room for it."""
    most = limits.MAX_EVALUATION_SIZE // 4  # letters, of four bytes at most
    total = len(separator) * max(len(parts) - 1, 0)
    for part in parts:
        if total > most:
            break
        total += estimated_size(part, most)
    room(4 * total)


# --- the filters of its own -------------------------------------------------------------------------------------------

def _counted(values: Iterable[Any]) -> Iterator[Any]:
    """The values, each counted as it comes, its references too: `range(n) | map(...)` repeats any limit n times."""
    for one in values:
        charge(estimated_size(one) + NEW)
        yield one


def _ticking(values: Iterable[Any]) -> Iterator[Any]:
    """The values, the time looked at between them; the letters of a text are objects made for it."""
    return each(values, NEW if isinstance(values, str) else 1)


def _few(values: Iterable[Any]) -> Iterator[Any]:
    """The values for a filter that puts them in order: no more than MAX_SORTED."""
    yield from itertools.islice(values := each(values), MAX_SORTED)
    for _more in values:
        raise SecurityError(f"at most {MAX_SORTED} elements are put in order")


def _small(value: Any) -> Any:
    """What the filters that put in order compare: a text in small letters. All these copies are held until they are done."""
    if not isinstance(value, str):
        return value
    check_cases(value)
    return own(value.lower())


def _key(environment: Any, attribute: Any, case_sensitive: bool, make: Any = make_attrgetter, **more: Any) -> Any:
    return make(environment, attribute, postprocess=None if case_sensitive else _small, **more)


@pass_environment
def _sort(environment: Any, value: Any, reverse: bool = False, case_sensitive: bool = False, attribute: Any = None) -> list[Any]:
    return sorted(_few(value), key=_key(environment, attribute, case_sensitive, make_multi_attrgetter), reverse=reverse)


@pass_environment
def _unique(environment: Any, value: Any, case_sensitive: bool = False, attribute: Any = None) -> Iterator[Any]:
    key, seen = _key(environment, attribute, case_sensitive), set()
    for one in _few(value):
        if (found := key(one)) not in seen:
            seen.add(found)
            yield one


@pass_environment
def _groupby(environment: Any, value: Any, attribute: Any, default: Any = None, case_sensitive: bool = False) -> list[Any]:
    """(the value of the first of them, the elements that have it) of each value."""
    key, shown = (_key(environment, attribute, one, default=default) for one in (case_sensitive, True))
    groups = [list(some) for _key_of_all, some in itertools.groupby(sorted(_few(value), key=key), key)]
    return [(shown(some[0]), some) for some in groups]


def _dictsort(value: Any, case_sensitive: bool = False, by: str = "key", reverse: bool = False) -> list[Any]:
    if by not in ("key", "value"):
        raise SecurityError("dictsort goes by key or by value")
    at = ("key", "value").index(by)
    return sorted(_few(value.items()), key=lambda one: one[at] if case_sensitive else _small(one[at]), reverse=reverse)


def _without_tags(value: Any) -> str:
    """The text of HTML: no tags, no comments, its characters as they read, white space as one space; one pass."""
    text, kept, at, comments = text_of(value), [], 0, True
    room(NEW * (text.count("<") + text.count("&") + pieces(text)))  # each a text of its own on the way
    for _turn in _turns():
        if (start := text.find("<", at)) < 0:
            break
        end = -1
        if comments and text.startswith("<!--", start):
            end = text.find("-->", start)
            comments = end >= 0  # none ends from here on
            end = end + 2 if comments else end
        if end < 0:
            end = text.find(">", start)
        if end < 0:
            break
        kept.append(text[at:start])
        at = end + 1
    kept.append(text[at:])
    return " ".join(html.unescape("".join(kept)).split())


def _center(value: Any, width: int = 80) -> str:
    check_width(width)
    return text_of(value).center(width)


def _indent(value: Any, width: Any = 4, first: bool = False, blank: bool = False) -> str:
    check_width(width)
    text, margin = text_of(value), width if isinstance(width, str) else " " * int(width)
    check_result(len(text) + (text.count("\n") + 1) * len(margin))
    lines = [line if number == 0 and not first or not (line or blank) else margin + line
             for number, line in enumerate(text.split("\n"))]
    return "\n".join(lines)


def _format(value: Any, *args: Any, **kwargs: Any) -> str:
    template = text_of(value)
    check_format(template, percent_format(template), (*args, *kwargs.values()))
    return template % (kwargs or args)


@pass_eval_context
def _join(eval_ctx: Any, value: Any, d: str = "", attribute: Any = None) -> str:
    parts, d = listed(value), text_of(d)
    if attribute is not None:
        parts = [*map(make_attrgetter(eval_ctx.environment, attribute), parts)]
    parts = [written_number(one) if isinstance(one, float) else one for one in parts]
    check_join(d, parts)
    return sync_do_join(eval_ctx, parts, d)


def _replace(value: Any, old: Any, new: Any, count: Any = None) -> str:
    text, old, new = map(text_of, (value, old, new))
    check_result(replace_size(text, old, new, count))
    return text.replace(old, new, -1 if count is None else count)


def _concat(parts: Any) -> str:
    texts = [text_of(one) for one in parts]
    room(sum(map(getsizeof, texts)))
    return "".join(texts)


def _trim(value: Any, chars: Any = None) -> str:
    text = text_of(value)
    check_needle(text, chars)
    return text.strip(chars)


def _wordwrap(value: Any, width: int = 79, break_long_words: bool = True, wrapstring: Any = None,
              break_on_hyphens: bool = True) -> str:
    text, line_end = text_of(value), "\n" if wrapstring is None else text_of(wrapstring)
    if len(text) > MAX_WRAPPED:
        raise SecurityError(f"wordwrap takes a text of at most {MAX_WRAPPED} characters")
    lines = [line for part in text.splitlines() for line in textwrap.wrap(
        part, width=width, expand_tabs=False, replace_whitespace=False, break_long_words=break_long_words,
        break_on_hyphens=break_on_hyphens) or [""]]
    check_result(len(text) + len(lines) * len(line_end))
    return line_end.join(lines)


@pass_environment
def _sum(environment: Any, values: Any, attribute: Any = None, start: Any = 0) -> Any:
    """Numbers added up; lists put one after another ({{ pages|sum(start=[]) }}), in one pass."""
    if attribute is not None:
        values = map(make_attrgetter(environment, attribute), values)
    if isinstance(start, list):
        found = list(start)
        for one in values:
            if not isinstance(one, (list, tuple)):
                raise TypeError("sum that starts with a list adds lists")
            charge(8 * len(one) + 1)
            found += one
        return found
    if not isinstance(start, (int, float)):
        raise SecurityError("sum starts with a number or a list")
    return sum(_ticking(values), start)


def _tojson(value: Any, indent: Any = None) -> str:
    """JSON as a plain text. Jinja's own is one for HTML pages: `&` written as a code, and whatever was put to it with +
    escaped (audit of 24. 12.). Two things of it stay: the keys in order, so two equal objects are one text, and an
    apostrophe as a code: in a command or a query between '…' no data ends the quotes (review of the audit's changes)."""
    text = as_json(value, indent=_json_indent(indent), sort_keys=True)
    longer(text, 5 * text.count("'"))
    return text.replace("'", "\\u0027")


def _json_indent(given: Any) -> Any:
    if given is not None and not (isinstance(given, int) and 0 <= given <= MAX_INDENT):
        raise SecurityError(f"JSON is indented by at most {MAX_INDENT}")
    return given


def _stringify(value: Any, indent: Any = None) -> str:
    """JSON as JSON.stringify of JavaScript writes it, for a signature or somebody to read: the keys in their order, no blanks
    without an indent, 10 for 10.0, every letter as it is; nothing for a field that is not there."""
    return "" if isinstance(value, Undefined) else stringified(value, _json_indent(indent) or None)


def _escape(value: Any) -> str:
    text = text_of(value)
    longer(text, 5 * sum(map(text.count, "&<>\"'")))
    return html.escape(text)


def _wordcount(value: Any) -> int:
    """A piece at a time: the search in a long text without a word lets nobody else go on until its end."""
    text, found = text_of(value), 0
    for start in range(0, len(text), PIECE):
        found += sum(1 for _ in _ticking(WORD.finditer(text, start, start + PIECE)))
        if start and WORD.fullmatch(text, start - 1, start + 1):  # one word of both pieces
            found -= 1
    return found


PARSED = 32  # how many times the letters of a JSON text its data take at most: [{},{},…]
# A number a text writes, for the steps too (nodes/values.py). Read in one way only: a field of a webhook with a hundred
# thousand digits and a letter kept the whole server for minutes
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,4})?")


def _is_nothing(value: Any) -> bool:
    return value is None or isinstance(value, Undefined)


def _number(value: Any, nothing: Any = Undefined()) -> Any:
    """The number a value is, or writes as a text ("12.50"), a whole one without decimals. int and float make 0 of what is none,
    and a sum with it was wrong without a word: here it is refused; `nothing`: what nothing gives instead, as number(none)."""
    if _is_nothing(value) and not isinstance(nothing, Undefined):
        return nothing
    found = value
    if isinstance(value, str) and NUMBER.fullmatch(written := value.strip()):
        found = float(written) if set(written) & set(".eE") else int(written)
    if isinstance(found, bool) or not isinstance(found, (int, float)) or isinstance(found, float) and not math.isfinite(found):
        said = "nothing" if _is_nothing(value) else repr(text_of(value))[:50]
        raise ValueError(f"{said} is no number")
    return int(found) if isinstance(found, float) and found.is_integer() and abs(found) < 1e21 else found


def _written(value: Any, nothing: Any = "") -> Any:
    """The value as it stands in a text: nothing is empty (or `nothing`, as text(none)), yes is true, a list or an object is
    JSON. What Jinja makes a text of itself (~, upper, replace) has None and True in it."""
    return nothing if _is_nothing(value) else str(finalize(value))


def _decimals(value: Any, places: Any = 0) -> str:
    """The number with so many decimals, a half rounded up as on a bill: 0.125 with two is 0.13, where "%.2f" makes 0.12."""
    if isinstance(places, bool) or not isinstance(places, int) or not 0 <= places <= MAX_DECIMALS:
        raise SecurityError(f"decimals takes 0 to {MAX_DECIMALS}")
    number = _number(value) or 0  # no -0.0
    if abs(number) >= 1e21:
        return text_of(number)
    return format(ON_A_BILL.quantize(Decimal(number), Decimal(1).scaleb(-places)), "f")


def _from_json(value: Any) -> Any:
    """The data a JSON text writes; what is no text is data already."""
    if not isinstance(value, str):
        return value
    room(PARSED * len(value))
    return strict_json.loads(value)


def alike(value: Any, other: Any) -> bool:
    """The test `alike`: whether the two are the same, also when one is a number and the other a text that writes it (5 and "5",
    yes and 1); nothing is alike only nothing."""
    value, other = (None if _is_nothing(one) else one for one in (value, other))
    if value is None or other is None or isinstance(value, str) == isinstance(other, str):
        return value == other
    text, number = (value, other) if isinstance(value, str) else (other, value)
    if not isinstance(number, (int, float)):
        return False
    text = text.strip()
    return not number if not text else NUMBER.fullmatch(text) is not None and _number(text) == number


def _shell_quote(value: Any) -> str:
    """A value as one word of a shell command, whatever it holds (an SSH step or block; security review of 7. 12.)."""
    text = text_of(value)
    longer(text, 4 * text.count("'"))
    return shlex.quote(text)


def field(value: Any) -> Any:
    """A field, or nothing: `json.items` of an object without the field was its method, "<built-in method items of …>" in
    a text and something that is there to a condition (an API that leaves an empty list out; audit of 24. 12. 2026)."""
    return ChainableUndefined() if isinstance(value, METHOD) else value


def _referred(made: Any) -> Any:
    """A list or an object the expression itself writes: [json.a, json.a, …] takes nothing to make, and much to compare
    (nine hundred lists of 4 MB held the server for six seconds)."""
    for one in made.values() if isinstance(made, dict) else made:
        if isinstance(one, (list, tuple, dict)):
            charge(estimated_size(one))
    return made


def _pprint(value: Any) -> str:
    if estimated_size(value, MAX_WRAPPED) > MAX_WRAPPED:
        raise SecurityError(f"pprint takes at most {MAX_WRAPPED} characters")
    return pprint.pformat(value)


def own_filters(jinja: dict[str, Any]) -> dict[str, Any]:
    """Every filter by its name; `jinja`: its own ones."""
    @pass_context
    def map_filter(context: Any, value: Any, *args: Any, **kwargs: Any) -> Iterator[Any]:
        return _counted(jinja["map"](context, value, *args, **kwargs))

    def round_filter(value: Any, precision: int = 0, method: str = "common") -> Any:
        if not isinstance(precision, int) or abs(precision) > MAX_PRECISION:
            raise SecurityError(f"at most {MAX_PRECISION} decimal places")
        return jinja["round"](value, precision, method)

    def integer(value: Any, default: Any = 0, base: int = 10) -> Any:
        check_short(value, MAX_DIGITS)
        return jinja["int"](value, default, base)

    def urlencode(value: Any) -> str:
        size = getsizeof(value) if isinstance(value, str) else estimated_size(value, limits.MAX_EVALUATION_SIZE // 12)
        room(12 * size)  # %F0%9F%98%80 of one letter
        return jinja["urlencode"](value)

    def title(value: Any) -> str:
        text = text_of(value)
        room(NEW // 2 * len(text))  # each word and each space is a text of its own first
        return jinja["title"](text)

    def cased(name: str) -> Any:
        def made(value: Any) -> str:
            text = text_of(value)
            check_cases(text)
            return str(jinja[name](text))
        return made

    @pass_eval_context
    def urlize(eval_ctx: Any, value: Any, *args: Any, **kwargs: Any) -> str:
        text = text_of(value)
        for one in (text, *args, *kwargs.values()):
            check_short(one, MAX_LINKED if one is text else 100)
        return str(jinja["urlize"](eval_ctx, text, *args, **kwargs))

    @pass_eval_context
    def xmlattr(eval_ctx: Any, value: Any, autospace: bool = True) -> str:
        room(6 * _as_text(value))
        return str(jinja["xmlattr"](eval_ctx, value, autospace))

    def ticking(name: str, passes: Any) -> Any:
        """Jinja's filter of the name, the time looked at between its values; of nothing (null, 0) it gives nothing, as it
        did; `passes`: what Jinja gives it first."""
        return passes(lambda first, value, *args, **kwargs: jinja[name](first, _ticking(value or ()), *args, **kwargs))

    makes = {"center": _center, "e": _escape, "escape": _escape, "forceescape": _escape, "format": _format,
             "indent": _indent, "int": integer, "items": lambda value: each(jinja["items"](value)), "join": _join,
             "list": listed, "map": map_filter, "pprint": _pprint, "replace": _replace, "round": round_filter,
             "shell_quote": _shell_quote, "striptags": _without_tags, "sum": _sum, "title": title, "tojson": _tojson,
             "trim": _trim, "urlencode": urlencode, "urlize": urlize, "wordwrap": _wordwrap, "xmlattr": xmlattr, CONCAT: _concat,
             PART: lambda value, start, stop, step: value[slice(start, stop, step)],
             "text": _written, "decimals": _decimals, "fromjson": _from_json, "stringify": _stringify, "dictsort": _dictsort, "groupby": _groupby, "sort": _sort, "unique": _unique,
             **{name: jinja[name] for name in MAKING},
             **{name: cased(name) for name in ("capitalize", "lower", "upper")},
             **{name: ticking(name, pass_context) for name in ("reject", "rejectattr", "select", "selectattr")}}
    found = {**{name: jinja[name] for name in PICKING}, "safe": text_of, "string": text_of, VALUE: field, MADE: _referred,
             "wordcount": _wordcount, "number": _number,
             **{name: ticking(name, pass_environment) for name in ("max", "min")},
             **{name: _making(filter_) for name, filter_ in makes.items()}}
    return {**found, **{name: _looking(found[name], at) for name, at in ATTRIBUTE.items()}}


def _making(filter_: Any) -> Any:
    """The filter, what it gives counted."""
    @functools.wraps(filter_)  # what Jinja gives it first is written on the function
    def counted(*args: Any, **kwargs: Any) -> Any:
        return own(filter_(*args, **kwargs))

    return counted


def _looking(filter_: Any, at: int | None) -> Any:
    """The filter, the attribute it looks at of each element checked: `at` among what follows its value."""
    @functools.wraps(filter_)
    def checked(*args: Any, **kwargs: Any) -> Any:
        for one in (kwargs.get("attribute"), *(args[2 + at:3 + at] if at is not None else ())):
            check_short(one, MAX_PATH)
        return filter_(*args, **kwargs)

    return checked
