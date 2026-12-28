# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an item is (design of runs, B2, B12): {"json": data, "binary": {name: file}}, where data is
a JSON object and each file a FileRef as JSON (flowyard.files): only its description, never its
content. to_data() turns what a step made into JSON; by_name() is what a step is read by its name with."""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from ..i18n_keys import N_
from ..strict_json import whole
from . import StepFailed

Item = dict[str, Any]


class Linked(dict):
    """An item a step gave in a run, and `of`: the item it was made of, or several (engine/links.py); None: nobody knows."""

    __slots__ = ("of",)

    def __init__(self, *given: Any, of: Any = None) -> None:
        super().__init__(*given)
        self.of = of


MAX_DEPTH = 64
TOO_DEEP = N_("The data is nested too deeply (more than 64 levels).")
MAX_BITS = 14_000  # of a whole number: about 4200 digits, a little under what Python writes and reads
TOO_LONG = N_("A whole number in the data is too long (more than 4200 digits).")


def to_data(value: Any, depth: int = 0) -> Any:
    """`value` as JSON: keys become text, bytes text (UTF-8, what does not fit as �), NaN and
    infinity null, times ISO text, sets and tuples lists, anything else its text. Deeper than
    MAX_DEPTH, or a whole number no JSON is read with: StepFailed."""
    if depth > MAX_DEPTH:
        raise StepFailed(TOO_DEEP)
    if isinstance(value, str):
        return whole(value)
    if value is None or isinstance(value, (bool, int)):
        if value and value.bit_length() > MAX_BITS:
            raise StepFailed(TOO_LONG)
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, Mapping):
        return {whole(str(key)): to_data(inner, depth + 1) for key, inner in value.items()}
    if isinstance(value, (list, tuple, set, frozenset, range)):
        return [to_data(inner, depth + 1) for inner in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return whole(str(value))


def item(data: Any, binary: Mapping[str, Any] | None = None) -> Linked:
    """An item of `data` (an object; anything else becomes {"value": data}) and its files."""
    data = to_data(data)
    made = Linked({"json": data if isinstance(data, dict) else {"value": data}})
    if binary:
        made["binary"] = {str(name): dict(ref) for name, ref in binary.items() if isinstance(ref, Mapping)}
    return made


def checked(value: Any) -> Linked:
    """An item as a step gave it, made sure: {"json": ..., "binary"?: ...}."""
    if isinstance(value, Mapping) and "json" in value:
        return item(value.get("json"), value.get("binary"))
    return item(value)


def size_of(value: Any) -> int:
    """How many bytes `value` takes as compact JSON."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def data_of(items: list[Item]) -> list[dict[str, Any]]:
    """The data of items, as expressions see them (items, steps)."""
    return [one.get("json", {}) for one in items]


def by_name(kind: Any, outputs: Mapping[str, list[Item]], skipped: bool) -> list[Item]:
    """The items a step is read by its name with (steps["..."]): all its outputs' one after another, a loop's Done; what a
    step that did not run (turned off) gave on to each output, once."""
    if kind == "loop":
        return list(outputs.get("done", []))
    if skipped:
        return list(next((items for items in outputs.values() if items), []))
    return [one for items in outputs.values() for one in items]


def files_of(one: Item) -> dict[str, dict[str, Any]]:
    """An item's files as expressions see them: name, type and size, never the id or content."""
    return {name: {"name": ref.get("name"), "mime": ref.get("mime"), "size": ref.get("size")}
            for name, ref in (one.get("binary") or {}).items()}
