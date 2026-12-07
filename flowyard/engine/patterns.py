# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regular expressions in steps (spec 2026-11-29-flowyard-regex-and-step-data-design.md; plan 18):
the five functions of expressions and the conditions "matches" and "does not match".

A pattern can take exponential time (catastrophic backtracking), and neither the run's deadline nor
Cancel can cut code that runs in C. So every match goes through the library regex with a timeout and
lets other threads run meanwhile (concurrent): TIMEOUT seconds for a match, and EVALUATION_SECONDS for
all the matches of one evaluation of an expression (review of plan 18, I2: a preview holds a thread).
A pattern has at most MAX_PATTERN characters and a text at most MAX_TEXT bytes; what a call gives (its
replacements, matches or pieces) at most MAX_RESULT characters, charged to the evaluation's size budget
too (I1). Patterns are compiled once (a cache). A pattern that fails is PatternFailed, an
ExpressionError whose text is a sentence; `.message` and `.values` say it in a step's error."""
from __future__ import annotations

import contextvars
import functools
import json
import time
from typing import Any

import regex

from ..i18n_keys import N_
from .limits import ExpressionError, _charge

TIMEOUT = 1.0
EVALUATION_SECONDS = 2.0
MAX_PATTERN = 1000
MAX_TEXT = 2**20
MAX_RESULT = 2 * 2**20
MAX_MATCHES = 10_000
PATTERN_FAILED = N_("The regular expression “{pattern}” could not be used: {detail}")
PATTERN_SLOW = N_("The regular expression “{pattern}” took longer than 1 s.")
PATTERN_TOO_LONG = N_("A regular expression has at most 1000 characters.")
TEXT_TOO_LONG = N_("A text for a regular expression has at most 1 MB.")
RESULT_TOO_LONG = N_("What a regular expression gives has at most 2 MB.")

# When the matches of the evaluation that runs in this context must have ended (None: no evaluation).
_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar("flowyard_regex_deadline", default=None)


class PatternFailed(ExpressionError):
    def __init__(self, message: str, **values: Any) -> None:
        super().__init__(message.format(**values))
        self.message, self.values = message, values


def evaluation_started() -> Any:
    """The matches of an evaluation of an expression share EVALUATION_SECONDS (expressions.evaluate)."""
    return _deadline.set(time.monotonic() + EVALUATION_SECONDS) if _deadline.get() is None else None


def evaluation_ended(token: Any) -> None:
    if token is not None:
        _deadline.reset(token)


def _timeout(pattern: str) -> float:
    deadline = _deadline.get()
    if deadline is None:
        return TIMEOUT
    left = deadline - time.monotonic()
    if left <= 0:
        raise PatternFailed(PATTERN_SLOW, pattern=pattern[:80])
    return min(TIMEOUT, left)


@functools.lru_cache(maxsize=256)
def _compiled(pattern: str) -> Any:
    return regex.compile(pattern)


def _pattern(pattern: Any) -> str:
    return pattern if isinstance(pattern, str) else _text(pattern)


def compiled(pattern: Any) -> Any:
    pattern = _pattern(pattern)
    if len(pattern) > MAX_PATTERN:
        raise PatternFailed(PATTERN_TOO_LONG)
    try:
        return _compiled(pattern)
    except regex.error as error:
        raise PatternFailed(PATTERN_FAILED, pattern=pattern[:80], detail=str(error)) from None


def _text(value: Any) -> str:
    """A value as text: a list or an object as JSON, as Set fields writes them (review of plan 18, M7)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, default=str)
    else:
        text = str(value)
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
        _charge(len(piece))
        return piece


def _run(pattern: Any, work: Any) -> Any:
    found = compiled(pattern)
    try:
        return work(found, _timeout(_pattern(pattern)))
    except TimeoutError:
        raise PatternFailed(PATTERN_SLOW, pattern=_pattern(pattern)[:80]) from None
    except (IndexError, regex.error) as error:  # no such group, a replacement that does not fit
        raise PatternFailed(PATTERN_FAILED, pattern=_pattern(pattern)[:80], detail=str(error) or "no such group") from None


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
            matches.append(tally.add(match.group(group) or ""))
            if len(matches) >= MAX_MATCHES:
                break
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
        tally = _Tally()
        return [tally.add(piece or "") for piece in  # one piece at a time, counted as it comes
                found.splititer(text, maxsplit=MAX_MATCHES, timeout=timeout, concurrent=True)]
    return _run(pattern, pieces)


# The globals of expressions (expressions.FlowyardSandbox).
GLOBALS = {"regex_test": test, "regex_extract": extract, "regex_extract_all": extract_all,
           "regex_replace": replace, "regex_split": split}
