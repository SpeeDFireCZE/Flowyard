# SPDX-License-Identifier: AGPL-3.0-or-later
"""A whole number somebody typed or sent. str.isdigit() alone takes "²" and other scripts' digits, and int() raises on
the first and on thousands of digits: every form, address and step value goes through here."""
from __future__ import annotations

import math
from typing import Any

from .i18n_keys import N_

WHOLE_NUMBER = N_("Enter a whole number from {low} to {high}.")


def whole(value: Any, low: int, high: int) -> int | None:
    """The number written with the digits 0-9 (spaces around it aside) from `low` to `high`; None for anything else."""
    text = value.strip() if isinstance(value, str) else ""
    if not (text.isascii() and text.isdigit() and len(text) <= 18):
        return None
    return int(text) if low <= int(text) <= high else None


def is_number(value: Any) -> bool:
    """A number of JSON a database and the editor can hold: not true or false, NaN, infinity, nor one past a float."""
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError:
        return False
