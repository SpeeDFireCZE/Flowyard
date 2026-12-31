# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which value comes before another and which two are the same, for the steps (Sort, Remove duplicates) and for expressions (changes.py)."""
from __future__ import annotations

import json
from typing import Any

from .alike import as_seen, common
from .numbers import Reader, amount


def written(value: Any) -> str:
    """The value as JSON, its fields in order: the same for the same data only. What is no data (a time in an expression) as a text."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def join_key(value: Any) -> str:
    """One text for all the values that Merge and Compare pair, that Summarize puts into one group, and that Remove duplicates and the
    filter `distinct` take for the same (alike.common())."""
    return written(common(value))


def order(value: Any, read: Reader = amount) -> tuple[int, Any]:
    """The place of a value among others: numbers, as `read` has those of its column, then texts by their letters, then the
    rest as JSON."""
    found = read(value)
    if found is not None:
        return 0, found
    return (1, as_seen(value).casefold()) if isinstance(value, str) else (2, written(value))
