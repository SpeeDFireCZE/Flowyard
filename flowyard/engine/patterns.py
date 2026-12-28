# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regular expressions in steps (spec 2026-11-29-flowyard-regex-and-step-data-design.md; plan 18):
the five functions of expressions and the conditions "matches" and "does not match".

A pattern can take exponential time (catastrophic backtracking), and neither the run's deadline nor
Cancel can cut code that runs in C. So every match goes through the library regex with a timeout and
lets other threads run meanwhile (concurrent): TIMEOUT seconds for a match, and limits.PATTERNS_SECONDS for
all the matches of one evaluation of an expression.
A pattern has at most MAX_PATTERN characters and a text at most MAX_TEXT bytes; what a call gives (its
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

from ..i18n_keys import N_
from .limits import ExpressionError, budget, charge
from .plain import as_json, written_number

TIMEOUT = 1.0
MAX_PATTERN = 1000
MAX_TEXT = 2**20
MAX_RESULT = 2 * 2**20
MAX_MATCHES = 100_000
CALLS_ITSELF = re.compile(r"(?<!\\)(?:\\\\)*\(\?(?:R|&|P>|[+-]?\d)")  # (?R), (?1), (?&name): one takes 600 MB in its second
PATTERN_FAILED = N_("The regular expression “{pattern}” could not be used: {detail}")
PATTERN_SLOW = N_("The regular expression “{pattern}” took longer than 1 s.")
PATTERN_TOO_LONG = N_("A regular expression has at most 1000 characters.")
TEXT_TOO_LONG = N_("A text for a regular expression has at most 1 MB.")
RESULT_TOO_LONG = N_("What a regular expression gives has at most 2 MB.")
TOO_MANY = N_("A regular expression gives at most 100 000 matches or pieces.")
RECURSIVE = N_("A regular expression that calls itself, as (?R) does, is not allowed.")


class PatternFailed(ExpressionError):
    def __init__(self, message: str, **values: Any) -> None:
        super().__init__(message.format(**values))
        self.message, self.values = message, values


@contextlib.contextmanager
def _timed(pattern: str) -> Iterator[float]:
    """How long the match may take; what it took is less for the others of the evaluation."""
    evaluation = budget.get()
    if evaluation is None:  # a condition's: no expression around it
        yield TIMEOUT
        return
    if evaluation.patterns <= 0:
        raise PatternFailed(PATTERN_SLOW, pattern=pattern[:80])
    began = time.monotonic()
    try:
        yield min(TIMEOUT, evaluation.patterns)
    finally:
        evaluation.patterns -= time.monotonic() - began


@functools.lru_cache(maxsize=256)
def _compiled(pattern: str) -> Any:
    return regex.compile(pattern)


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
    try:
        with _timed(pattern) as seconds:
            return work(_compiled(pattern), seconds)
    except TimeoutError:
        raise PatternFailed(PATTERN_SLOW, pattern=pattern[:80]) from None
    except (IndexError, regex.error) as error:  # no pattern, no such group, a replacement that does not fit
        raise PatternFailed(PATTERN_FAILED, pattern=pattern[:80], detail=str(error) or "no such group") from None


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
