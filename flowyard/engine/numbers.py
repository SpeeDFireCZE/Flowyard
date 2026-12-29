# SPDX-License-Identifier: AGPL-3.0-or-later
"""A number in a text, as machines and as people write one, read the same way by the steps (nodes/values.py) and by expressions."""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from typing import Any

# Read in one way only: a field of a webhook with a hundred thousand digits and a letter kept the whole server for minutes
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,4})?")
WHOLE = re.compile(r"[+-]?[0-9]{1,4300}")  # as many digits as Python reads
LONGEST = 10_000  # letters of a text that may be a number: nine million digits took half a second each time (review of plan 92)
# As people write them: decimals after a comma or a dot, and between the thousands a space, or the other of the two
BY_HAND = re.compile(r"""[+-]?(?:
    (?:[0-9]+|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+)(?:[.,][0-9]+)?  # 12,50 or 1 250.50
    |[1-9][0-9]{0,2}(?:,[0-9]{3})+\.[0-9]+  # 1,250.50
    |[1-9][0-9]{0,2}(?:\.[0-9]{3})+,[0-9]+  # 1.250,50
    |[1-9][0-9]{0,2}(?:,[0-9]{3}){2,}  # 1,250,000
    )""", re.VERBOSE)
UNSURE = re.compile(r"[+-]?[1-9][0-9]{0,2}[.,][0-9]{3}")  # 1,250: more than a thousand to some, more than one to others
MILLIONS = re.compile(r"[+-]?[1-9][0-9]{0,2}(?:\.[0-9]{3}){2,}")  # 1.250.000; it may be a version too


def number(value: Any) -> int | float | None:
    """The number a value is, or writes as a text. A whole one keeps every digit: order numbers, SIM cards and ids of 17
    digits and more were the same one as a floating-point number, and Merge gave a person another's data. None for
    anything else: yes and no, "1_0", "nan", digits of other scripts."""
    if isinstance(value, str):
        written = value.strip() if len(value) <= LONGEST else ""
        value = int(written) if WHOLE.fullmatch(written) else float(written) if NUMBER.fullmatch(written) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if isinstance(value, int) or math.isfinite(value) else None


Reader = Callable[[Any], int | float | None]


def _by_hand(written: str) -> tuple[int | float | None, str | None]:
    """(the number a person wrote so, the sign that surely stands before decimals in it); None for what is none, or may be
    read in two ways."""
    found = number(written)
    if found is not None:
        return found, "." if "." in written else None
    if not BY_HAND.fullmatch(written):
        return None, None
    written = re.sub(r"\s", "", written)
    # the sign between the thousands is there more than once, or before the other
    thousands = "," if written.count(",") > 1 or written.rfind(",") < written.rfind(".") else "."
    decimals = "," if thousands == "." and "," in written else "." if "," in written or "." in written else None
    return number(written.replace(thousands, "").replace(",", ".")), decimals


def amounts(column: Iterable[Any]) -> Reader:
    """What reads the numbers of one column of data: as number() has them, or as people write them into a sheet, "12,50",
    "1 250,50", "1.250,50", "1,250.50". What a sign means is seen in the whole column: beside "980,00" a "1.250" is more than
    a thousand, and beside "12.50" a "1,250" is. Where nothing shows it, "1.250" is what a machine writes, one and a quarter,
    and "1,250" is no number; where both signs stand before decimals, neither is. A parameter, a time and what is a key or an
    id are read by number() alone."""
    known = {one: _by_hand(one) for one in {value.strip() for value in column if isinstance(value, str) and len(value) <= LONGEST}}
    signs = {sign for one, (_number, sign) in known.items() if sign and not UNSURE.fullmatch(one)}

    def read(value: Any) -> int | float | None:
        if not isinstance(value, str) or len(value) > LONGEST:
            return number(value)
        one = value.strip()
        if UNSURE.fullmatch(one):
            sign = "," if "," in one else "."
            if signs == {sign} or (not signs and sign == "."):
                return number(one.replace(",", "."))
            return number(one.replace(sign, "")) if signs and sign not in signs else None
        if signs == {","} and MILLIONS.fullmatch(one):
            return number(one.replace(".", ""))
        return known[one][0] if one in known else _by_hand(one)[0]

    return read


def amount(value: Any) -> int | float | None:
    """The number of a value that stands alone."""
    return amounts([value])(value)
