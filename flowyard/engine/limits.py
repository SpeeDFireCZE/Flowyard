# SPDX-License-Identifier: AGPL-3.0-or-later
"""What one evaluation of an expression may take, for the sandbox, its filters and its regular expressions: the bytes it
makes, its own time, the time of its regular expressions. Whatever makes a text, a list or an object counts it (own());
what can make many times what it was given asks first (room()). A budget by letters let 98 characters take gigabytes
(review of the audit's changes, 25. 12. 2026)."""
from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import itertools
import sys
import time
from collections.abc import Iterator, Mapping
from typing import Any

from jinja2.sandbox import SecurityError

# In bytes of memory: room for an answer of 10 MiB (HTTP Request's cap) taken apart, put into another and written as text.
MAX_EVALUATION_SIZE = 128_000_000
EVALUATION_SECONDS = 5.0  # of the processor
PATTERNS_SECONDS = 2.0  # its regular expressions together: a preview holds a thread (review of plan 18, I2)
MAX_SEQUENCE_RESULT = 1_000_000  # characters and elements one operation (*, replace, join, indent, wordwrap) makes
CONTAINER = 16  # letters a list or an object counts beside what it holds, in estimated_size
NEW = 64  # bytes a small object takes, its place in a list with it: a piece of a text, a number of a range, a pair


class ExpressionError(Exception):
    """An expression could not be parsed or evaluated (including sandbox violations)."""

    @property
    def detail(self) -> Any:
        """What it says, as it was given: str() of it would lose the whole of a Beginning (explained.py)."""
        return self.args[0] if self.args else ""


@dataclasses.dataclass
class Budget:
    """What is left of an evaluation: the bytes it may still make, when (time.thread_time(): to wait for the database or
    for other threads is no work of its) it must have ended, and the seconds of its regular expressions."""

    size: int
    end: float
    patterns: float


# Of the evaluation running in this context (None outside one)
budget: contextvars.ContextVar[Budget | None] = contextvars.ContextVar("flowyard_expr_budget", default=None)


@contextlib.contextmanager
def evaluation_budget(seconds: float | None = None) -> Iterator[Budget]:
    """The budget of one evaluation, or of all that are worked out within the block (a preview of many values); `seconds`: when it has
    less than an evaluation has."""
    if (left := budget.get()) is not None:
        yield left
        return
    most = EVALUATION_SECONDS if seconds is None else seconds
    left = Budget(MAX_EVALUATION_SIZE, time.thread_time() + most, min(PATTERNS_SECONDS, most))
    token = budget.set(left)
    try:
        yield left
    finally:
        budget.reset(token)


@contextlib.contextmanager
def out_of_time() -> Iterator[None]:
    """The time of the block is not the evaluation's: a text is compiled once, for all the evaluations after."""
    began = time.thread_time()
    try:
        yield
    finally:
        left = budget.get()
        if left is not None:
            left.end += time.thread_time() - began


def room(size: int) -> None:
    """Refuse what would take `size` bytes when so many are not left; nothing is counted."""
    left = budget.get()
    if left is not None and size > left.size:
        raise SecurityError("the expression produces too much data")


def charge(size: int) -> None:
    """Count `size` bytes made, and look at the time."""
    left = budget.get()
    if left is None:
        return
    room(size)
    left.size -= size
    if time.thread_time() > left.end:
        raise SecurityError(f"the expression takes longer than {EVALUATION_SECONDS:.0f} s")


def give_back(size: int) -> None:
    """What was counted and is gone again."""
    left = budget.get()
    if left is not None:
        left.size += size


def own(made: Any) -> Any:
    """What an operation just made, counted: the bytes a text, a list or an object takes itself, not what it holds; of anything else the
    time (a line of numbers multiplied held the server: review of plan 91)."""
    charge(sys.getsizeof(made) if isinstance(made, (str, bytes, list, tuple, dict)) else 0)
    return made


def estimated_size(value: Any, most: int = 3_000_000) -> int:
    """About the letters of a value written out, every reference counted; it stops counting past `most`, so it is cheap
    even for a list of one large thing many times."""
    total, stack = 0, [value]
    while stack and total <= most:
        current = stack.pop()
        if isinstance(current, (str, bytes)):
            total += len(current)
        elif isinstance(current, (list, tuple)):
            total += len(current) + CONTAINER
            stack.extend(current if total <= most else ())
        elif isinstance(current, Mapping):
            total += len(current) + CONTAINER
            if total <= most:
                stack.extend(current.keys())
                stack.extend(current.values())
        else:
            total += 1 + (current.bit_length() // 3 if type(current) is int else 0)
    return total


def turns() -> Iterator[int]:
    """For a loop that goes over a text: the time is looked at now and then."""
    for number in itertools.count():
        if not number % 4096:
            charge(0)
        yield number
