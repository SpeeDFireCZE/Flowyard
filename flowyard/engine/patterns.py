# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regular expressions in steps (spec 2026-11-29-flowyard-regex-and-step-data-design.md; plan 18):
the five functions of expressions and the conditions "matches" and "does not match".

A pattern can take exponential time (catastrophic backtracking), and neither the run's deadline nor
Cancel can cut code that runs in C. So every match goes through the library regex with a timeout and
lets other threads run meanwhile (concurrent): TIMEOUT seconds for a match, and limits.PATTERNS_SECONDS for
all the matches of one evaluation of an expression.
A pattern has at most MAX_PATTERN characters and MAX_PIECES pieces, a text at most MAX_TEXT bytes; what a call gives (its
replacements, matches or pieces) at most MAX_RESULT characters, charged to the evaluation's size budget
too (I1). Patterns are compiled once (a cache). A pattern that fails is PatternFailed, an
ExpressionError whose text is a sentence; `.message` and `.values` say it in a step's error."""
from __future__ import annotations

import contextlib
import functools
import re
import time
from collections.abc import Iterator
from sys import getsizeof
from typing import Any

import regex
from regex import _main as library

from ..i18n_keys import N_
from .explained import Explained
from .limits import budget, charge
from .plain import as_json, written_number

TIMEOUT = 1.0
MAX_PATTERN = 1000
MAX_PIECES = 30_000  # up to 400 bytes each; what has to come 99 999 999 times would take all the memory there is
SMALL = 1000  # pieces: of larger patterns only a few are kept
KEEPING = 0.25  # seconds for a match with a group that repeats: the library keeps every match of it, a gigabyte in a second
MAX_TEXT = 2**20
MAX_RESULT = 2 * 2**20
MAX_MATCHES = 100_000
CALLS_ITSELF = re.compile(r"(?<!\\)(?:\\\\)*\(\?(?:R|&|P>|[+-]?\d)")  # (?R), (?1), (?&name): one takes 600 MB in its second
PATTERN_FAILED = N_("The regular expression “{pattern}” could not be used: {detail}")
PATTERN_SLOW = N_("The regular expression “{pattern}” took longer than 1 s.")
PATTERN_TOO_LONG = N_("A regular expression has at most 1000 characters.")
TOO_MANY_PIECES = N_("The regular expression “{pattern}” requires too many repetitions: written out it may have 30 000 parts at most.")
SLOW_GROUP = N_("The regular expression “{pattern}” took longer than 0.25 s, all that one with a group that repeats may take. Write the group as (?:…).")
TEXT_TOO_LONG = N_("A text for a regular expression has at most 1 MB.")
RESULT_TOO_LONG = N_("What a regular expression gives has at most 2 MB.")
TOO_MANY = N_("A regular expression gives at most 100 000 matches or pieces.")
RECURSIVE = N_("A regular expression that calls itself, as (?R) does, is not allowed.")


GRAMMAR = library._regex_core


class PatternFailed(Explained):
    """What a pattern could not do."""


@contextlib.contextmanager
def _timed(pattern: str, most: float) -> Iterator[float]:
    """How long the match may take, `most` seconds; what it took is less for the others of the evaluation."""
    evaluation = budget.get()
    if evaluation is None:  # a condition's: no expression around it
        yield most
        return
    if evaluation.patterns <= 0:
        raise PatternFailed(PATTERN_SLOW, pattern=pattern)
    began, seconds = time.monotonic(), min(most, evaluation.patterns)
    try:
        yield seconds
    except TimeoutError:
        # not by its own time, but by what the evaluation had left: nothing is. The library measures by the processor of the whole
        # process, beside other threads it ends sooner than the clock says, and what still seemed to be left was taken for the pattern's fault
        if seconds < most:
            evaluation.patterns = 0.0
        raise
    finally:
        evaluation.patterns -= time.monotonic() - began


def _read(pattern: str) -> Any:
    """The pattern as the library reads it, before it is compiled (regex._main._compile): counts stand in it in many ways, with (?x) in
    pieces and among notes, and a text in brackets is none."""
    flags = 0
    while True:
        source = library._Source(pattern)
        info = library._Info(flags, source.char_type, {})
        info.guess_encoding = library.UNICODE
        source.ignore_space = bool(info.flags & library.VERBOSE)
        source.use_unicode_space(bool(info.flags & library.VERSION1))
        try:
            return library._parse_pattern(source, info)
        except library._UnscopedFlagSet:  # a flag further on is of the whole
            flags = info.global_flags


def _parts(part: Any) -> list[Any]:
    return [one for value in vars(part).values() for one in (value if isinstance(value, (list, tuple)) else (value,)) if isinstance(one, GRAMMAR.RegexBase)]


def _pieces(part: Any) -> int:
    """How many pieces the library makes of it: each part is one itself, and what is in it is written out as often as it has to come, {n}, and
    once more where it may go on: a + in a + makes four of what is inside. The letters of a set are one."""
    inside = _parts(part)
    if isinstance(part, GRAMMAR.SetBase):
        letters = sum(isinstance(one, GRAMMAR.Character) for one in inside)
        return 1 + len(inside) - letters + letters // 40
    least = getattr(part, "min_count", 1)
    return 1 + sum(map(_pieces, inside)) * max(1, least + (getattr(part, "max_count", least) != least))


def _keeps(part: Any, again: bool = False) -> bool:
    """Whether a group in it repeats."""
    again = again or getattr(part, "max_count", 1) != 1
    return any((again and isinstance(one, GRAMMAR.Group)) or _keeps(one, again) for one in _parts(part))


@functools.lru_cache(maxsize=1024)
def _looked_at(pattern: str) -> tuple[int, bool]:
    read = _read(pattern)
    return _pieces(read), _keeps(read)


def _made(pattern: str) -> Any:
    return regex.compile(pattern, cache_pattern=False)  # kept here, and nowhere else


_small, _large = functools.lru_cache(maxsize=256)(_made), functools.lru_cache(maxsize=4)(_made)


def _compiled(pattern: str) -> tuple[Any, float]:
    """(the pattern, the seconds a match of it may take)."""
    pieces, keeps = _looked_at(pattern)
    if pieces > MAX_PIECES:
        raise PatternFailed(TOO_MANY_PIECES, pattern=pattern)
    return (_small if pieces <= SMALL else _large)(pattern), KEEPING if keeps else TIMEOUT


def _text(value: Any) -> str:
    """A value as text: a list or an object as JSON, as Set fields writes them (review of plan 18, M7)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (dict, list)):
        text = as_json(value)
    else:
        text = written_number(value) if isinstance(value, float) else str(value)
    if len(text.encode("utf-8", "surrogatepass")) > MAX_TEXT:
        raise PatternFailed(TEXT_TOO_LONG)
    return text


class _Tally:
    """What a call gives, counted as it is made (I1)."""

    def __init__(self) -> None:
        self.size = 0

    def add(self, piece: str) -> str:
        self.size += len(piece)
        if self.size > MAX_RESULT:
            raise PatternFailed(RESULT_TOO_LONG)
        charge(getsizeof(piece) + 8)
        return piece


def _run(pattern: Any, work: Any) -> Any:
    pattern = pattern if isinstance(pattern, str) else _text(pattern)
    if len(pattern) > MAX_PATTERN:
        raise PatternFailed(PATTERN_TOO_LONG)
    if CALLS_ITSELF.search(pattern):
        raise PatternFailed(RECURSIVE)
    most = TIMEOUT
    try:
        found, most = _compiled(pattern)
        with _timed(pattern, most) as seconds:
            return work(found, seconds)
    except (TimeoutError, MemoryError):
        raise PatternFailed(PATTERN_SLOW if most == TIMEOUT else SLOW_GROUP, pattern=pattern) from None
    except (IndexError, regex.error) as error:  # no pattern, no such group, a replacement that does not fit
        raise PatternFailed(PATTERN_FAILED, pattern=pattern, detail=str(error) or "no such group") from None


def test(text: Any, pattern: Any) -> bool:
    text = _text(text)
    return _run(pattern, lambda found, timeout: found.search(text, timeout=timeout, concurrent=True) is not None)


def extract(text: Any, pattern: Any, group: Any = 0) -> str:
    text = _text(text)

    def first(found: Any, timeout: float) -> str:
        match = found.search(text, timeout=timeout, concurrent=True)
        return (match.group(group) or "") if match else ""
    return _run(pattern, first)


def extract_all(text: Any, pattern: Any, group: Any = 0) -> list[str]:
    text = _text(text)

    def every(found: Any, timeout: float) -> list[str]:
        tally, matches = _Tally(), []
        for match in found.finditer(text, timeout=timeout, concurrent=True):
            if len(matches) >= MAX_MATCHES:
                raise PatternFailed(TOO_MANY)
            matches.append(tally.add(match.group(group) or ""))
        return matches
    return _run(pattern, every)


def replace(text: Any, pattern: Any, replacement: Any) -> str:
    text, replacement = _text(text), _text(replacement)

    def replaced(found: Any, timeout: float) -> str:
        tally = _Tally()
        tally.add(text)  # what stays of the text (counted once, at most 1 MB)
        return found.sub(lambda match: tally.add(match.expand(replacement)), text, timeout=timeout, concurrent=True)
    return _run(pattern, replaced)


def split(text: Any, pattern: Any) -> list[str]:
    text = _text(text)

    def pieces(found: Any, timeout: float) -> list[str]:
        # never splititer: past maxsplit it gives the rest again and again (regex 2026.12.10; audit of 24. 12.: a text
        # of 10 000 lines filled the memory). The groups of the pattern are pieces too.
        found_pieces = found.split(text, maxsplit=MAX_MATCHES + 1, timeout=timeout, concurrent=True)
        if len(found_pieces) > MAX_MATCHES * (found.groups + 1) + 1:
            raise PatternFailed(TOO_MANY)
        tally = _Tally()
        return [tally.add(piece or "") for piece in found_pieces]
    return _run(pattern, pieces)


# The globals of expressions (expressions.FlowyardSandbox).
GLOBALS = {"regex_test": test, "regex_extract": extract, "regex_extract_all": extract_all,
           "regex_replace": replace, "regex_split": split}
