# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compare two inputs (plan 32; spec 2026-12-04 AI and compare, §3; the owner's TODO of 3. 12.): A's and B's items
paired by key fields (a dot for depth; a key meets as Merge By a field meets it: 42 meets "42"), or by their order
without keys; then given out by Same (A's item), Different ({"a", "b", "different": the fields that differ}), Only in A
and Only in B. The fields compared are named, or all of both items' (empty). An item without a key field has no
partner; a key twice pairs the first of A with the first of B, the second with the second."""
from __future__ import annotations

from typing import Any

from ..i18n_keys import N_
from .base import NodeType, StepContext
from .data import _MISSING, _names, at
from .flow import _join_key

OUTPUTS = ("same", "different", "only_a", "only_b")


def _key(item: dict[str, Any], keys: list[str]) -> tuple[str, ...] | None:
    """The item's key, or None without one: a key field missing or empty (null; review of plan 32, M2)."""
    found = [at(item.get("json", {}), key) for key in keys]
    if any(value is _MISSING or value is None for value in found):
        return None
    return tuple(_join_key(value) for value in found)


def _same(first: Any, second: Any) -> bool:
    """Values as the keys meet (42 is "42", as in IF), true never 1; objects and lists field by field (review M1)."""
    if isinstance(first, dict) and isinstance(second, dict):
        return first.keys() == second.keys() and all(_same(first[name], second[name]) for name in first)
    if isinstance(first, list) and isinstance(second, list):
        return len(first) == len(second) and all(_same(one, other) for one, other in zip(first, second, strict=True))
    if isinstance(first, (dict, list)) or isinstance(second, (dict, list)):
        return False
    if first is _MISSING or second is _MISSING or first is None or second is None:
        return first is second
    return _join_key(first) == _join_key(second)


def _differences(one: dict[str, Any], other: dict[str, Any], fields: list[str]) -> list[str]:
    first, second = one.get("json", {}), other.get("json", {})
    if fields:  # named: a dot for depth
        return sorted(name for name in fields if not _same(at(first, name), at(second, name)))
    # all: the items' own fields, a dot in a name being part of it ("user.name" of a flat export; review I4)
    return sorted(name for name in set(first) | set(second)
                  if not _same(first.get(name, _MISSING), second.get(name, _MISSING)))


class Compare(NodeType):
    type = "compare"
    label = N_("Compare two inputs")
    description = N_("Pairs the items of A and B and gives them out as the same, different, or only in one.")
    group = "data"
    inputs = ("a", "b")
    input_labels = {"a": N_("A#an input of Merge"), "b": N_("B#an input of Merge")}
    outputs = OUTPUTS
    output_labels = {"same": N_("Same"), "different": N_("Different"), "only_a": N_("Only in A"),
                     "only_b": N_("Only in B")}
    params = [
        {"name": "keys", "from_input": "field", "several": True,
         "label": N_("Key fields"), "kind": "text", "default": "",
         "hint": N_("What pairs an item of A with one of B, such as id or customer.email, comma separated; empty: their "
                    "order.")},
        {"name": "fields", "from_input": "field", "several": True,
         "label": N_("Fields compared"), "kind": "text", "default": "",
         "hint": N_("Comma separated; empty: all fields of both items.")},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        first, second = list(ctx.inputs.get("a", [])), list(ctx.inputs.get("b", []))
        keys, fields = _names(ctx.param("keys", 0)), _names(ctx.param("fields", 0))
        out: dict[str, list[Any]] = {name: [] for name in OUTPUTS}
        pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        if keys:
            waiting: dict[tuple[str, ...], list[dict[str, Any]]] = {}
            for other in second:
                key = _key(other, keys)
                if key is not None:  # one without a key has no partner: Only in B below
                    waiting.setdefault(key, []).append(other)
            for one in first:
                key = _key(one, keys)
                partners = waiting.get(key)  # None for an item without a key field: no partner
                if partners:
                    pairs.append((one, partners.pop(0)))
                else:
                    out["only_a"].append(one)
            paired = {id(other) for _one, other in pairs}  # in B's own order (review M3)
            out["only_b"] = [other for other in second if id(other) not in paired]
        else:
            pairs = list(zip(first, second, strict=False))
            out["only_a"], out["only_b"] = first[len(pairs):], second[len(pairs):]
        for one, other in pairs:
            differ = _differences(one, other, fields)
            if differ:
                out["different"].append({"json": {"a": one.get("json", {}), "b": other.get("json", {}),
                                                  "different": differ}})
            else:
                out["same"].append(one)
        return out


STEPS: tuple[type[NodeType], ...] = (Compare,)
