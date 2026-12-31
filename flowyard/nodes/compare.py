# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compare two inputs (plan 32; spec 2026-12-04 AI and compare, §3; the owner's TODO of 3. 12.): A's and B's items
paired by key fields (a dot for depth; a key meets as Merge By a field meets it: 42 meets "42"), or by their order
without keys; then given out by Same (A's item), Different ({"a", "b", "different": the fields that differ}), Only in A
and Only in B. The fields compared are named, or all of both items' (empty), and are the same as IF has it. An item
without a value in a key field has no partner; a key twice pairs the first of A with the first of B, the second with
the second."""
from __future__ import annotations

from collections import deque
from typing import Any

from ..engine.fields import MISSING, at
from ..engine.items import Linked
from ..engine.order import join_key
from ..i18n_keys import N_
from .base import NodeType, StepContext
from .data import data_of, tell_unknown
from .values import names, nothing, same

OUTPUTS = ("same", "different", "only_a", "only_b")


def _key(ctx: StepContext, item: dict[str, Any], keys: list[str]) -> tuple[Any, ...] | None:
    """The item's key, or None without one: a key field missing or empty (review of plan 32, M2)."""
    found = [at(data_of(item), key) for key in ctx.each(keys)]
    return None if any(map(nothing, found)) else tuple(map(join_key, found))


def _differences(ctx: StepContext, one: dict[str, Any], other: dict[str, Any], fields: list[str]) -> list[str]:
    first, second = data_of(one), data_of(other)
    if fields:  # named: a dot for depth
        found = {name: (at(first, name), at(second, name)) for name in ctx.each(fields)}
    else:  # all: the items' own fields, a dot in a name being part of it ("user.name" of a flat export; review I4)
        found = {name: (first.get(name, MISSING), second.get(name, MISSING)) for name in {**first, **second}}
    return sorted(name for name, (left, right) in found.items() if not same(left, right))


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
        keys, fields = names(ctx.param("keys", 0)), names(ctx.param("fields", 0))
        tell_unknown(ctx, dict.fromkeys([*keys, *fields]))
        out: dict[str, list[Any]] = {name: [] for name in OUTPUTS}
        pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        if keys:
            waiting: dict[tuple[Any, ...], deque[int]] = {}  # places in B: the very same item may come by two ways
            for place, other in enumerate(ctx.each(second)):
                key = _key(ctx, other, keys)
                if key is not None:  # one without a key has no partner: Only in B below
                    waiting.setdefault(key, deque()).append(place)
            paired = set()
            for one in ctx.each(first):
                key = _key(ctx, one, keys)
                partners = waiting.get(key)  # None for an item without a key field: no partner
                if partners:
                    paired.add(partners[0])
                    pairs.append((one, second[partners.popleft()]))
                else:
                    out["only_a"].append(one)
            out["only_b"] = [other for place, other in enumerate(second) if place not in paired]  # in B's own order (review M3)
        else:
            pairs = list(zip(first, second, strict=False))
            out["only_a"], out["only_b"] = first[len(pairs):], second[len(pairs):]
        for one, other in ctx.each(pairs):
            differ = _differences(ctx, one, other, fields)
            if differ:
                out["different"].append(Linked({"json": {"a": data_of(one), "b": data_of(other), "different": differ}}, of=(one, other)))
            else:
                out["same"].append(one)
        return out


STEPS: tuple[type[NodeType], ...] = (Compare,)
