# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an item is (design of runs, B2, B12): {"json": data, "binary": {name: file}}, where data is
a JSON object and each file a FileRef as JSON (flowyard.files): only its description, never its
content. to_data() turns what a step made into JSON; shown() picks the items a run stores."""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from ..i18n_keys import N_
from . import StepFailed

Item = dict[str, Any]
MAX_DEPTH = 64
TOO_DEEP = N_("The data is nested too deeply (more than 64 levels).")


def to_data(value: Any, depth: int = 0) -> Any:
    """`value` as JSON: keys become text, bytes text (UTF-8, what does not fit as �), NaN and
    infinity null, times ISO text, sets and tuples lists, anything else its text. Deeper than
    MAX_DEPTH: StepFailed."""
    if depth > MAX_DEPTH:
        raise StepFailed(TOO_DEEP)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, Mapping):
        return {str(key): to_data(inner, depth + 1) for key, inner in value.items()}
    if isinstance(value, (list, tuple, set, frozenset, range)):
        return [to_data(inner, depth + 1) for inner in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def item(data: Any, binary: Mapping[str, Any] | None = None) -> Item:
    """An item of `data` (an object; anything else becomes {"value": data}) and its files."""
    data = to_data(data)
    made: Item = {"json": data if isinstance(data, dict) else {"value": data}}
    if binary:
        made["binary"] = {str(name): dict(ref) for name, ref in binary.items() if isinstance(ref, Mapping)}
    return made


def checked(value: Any) -> Item:
    """An item as a step gave it, made sure: {"json": ..., "binary"?: ...}."""
    if isinstance(value, Mapping) and "json" in value:
        return item(value.get("json"), value.get("binary"))
    return item(value)


def size_of(value: Any) -> int:
    """How many bytes `value` takes as compact JSON."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def shown(items: list[Item], max_bytes: int) -> tuple[list[Item], int]:
    """The items from the start that fit `max_bytes` together, and how many they are."""
    kept, used = [], 0
    for one in items:
        used += size_of(one)
        if used > max_bytes:
            break
        kept.append(one)
    return kept, len(kept)


def data_of(items: list[Item]) -> list[dict[str, Any]]:
    """The data of items, as expressions see them (items, steps)."""
    return [one.get("json", {}) for one in items]


def files_of(one: Item) -> dict[str, dict[str, Any]]:
    """An item's files as expressions see them: name, type and size, never the id or content."""
    return {name: {"name": ref.get("name"), "mime": ref.get("mime"), "size": ref.get("size")}
            for name, ref in (one.get("binary") or {}).items()}
