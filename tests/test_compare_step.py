# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 32, Task 4 (spec 2026-12-04 AI and compare, §3; TODO of 3. 12.): Compare two inputs pairs A's and B's items
by key fields (or by their order) and gives them out by Same, Different, Only in A and Only in B; Different says
which of the fields compared differ."""
from __future__ import annotations

from flowyard import nodes
from flowyard.nodes.base import StepContext
from tests._engine import context, node


def compared(params, a_items, b_items):
    step = nodes.REGISTRY["compare"]
    ctx = StepContext(node=node("c", "compare", "Compare", params), step=step, items=a_items + b_items,
                      run=context(), steps={}, inputs={"a": a_items, "b": b_items})
    return {name: [item["json"] for item in items] for name, items in step.run_batch(ctx).items()}


def items(*rows):
    return [{"json": row} for row in rows]


def test_items_are_paired_by_their_key_and_told_apart():
    a = items({"id": 1, "name": "Ada", "city": "Brno"}, {"id": 2, "name": "Bob", "city": "Praha"},
              {"id": 3, "name": "Cy", "city": "Ostrava"})
    b = items({"id": "2", "name": "Bob", "city": "Plzeň"}, {"id": 1, "name": "Ada", "city": "Brno"},
              {"id": 4, "name": "Dee", "city": "Zlín"})
    found = compared({"keys": "id", "fields": ""}, a, b)
    assert found["same"] == [{"id": 1, "name": "Ada", "city": "Brno"}]  # A's item
    assert found["different"] == [{"a": {"id": 2, "name": "Bob", "city": "Praha"},
                                   "b": {"id": "2", "name": "Bob", "city": "Plzeň"}, "different": ["city"]}]  # 2 is "2"
    assert found["only_a"] == [{"id": 3, "name": "Cy", "city": "Ostrava"}]
    assert found["only_b"] == [{"id": 4, "name": "Dee", "city": "Zlín"}]


def test_only_the_fields_named_are_compared():
    a, b = items({"id": 1, "name": "Ada", "seen": "today"}), items({"id": 1, "name": "Ada", "seen": "yesterday"})
    assert compared({"keys": "id", "fields": "name"}, a, b)["same"] == [{"id": 1, "name": "Ada", "seen": "today"}]


def test_without_keys_by_their_order():
    found = compared({"keys": "", "fields": ""}, items({"n": 1}, {"n": 2}, {"n": 3}), items({"n": 1}, {"n": 5}))
    assert [len(found[name]) for name in ("same", "different", "only_a", "only_b")] == [1, 1, 1, 0]


def test_a_missing_key_and_a_key_twice():
    a = items({"id": 1, "v": "x"}, {"id": 1, "v": "y"}, {"v": "no key"})
    b = items({"id": 1, "v": "x"}, {"id": 1, "v": "z"}, {"v": "no key"})
    found = compared({"keys": "id", "fields": ""}, a, b)
    assert found["same"] == [{"id": 1, "v": "x"}] and found["different"][0]["different"] == ["v"]
    assert found["only_a"] == [{"v": "no key"}] and found["only_b"] == [{"v": "no key"}]  # no key: no partner


def test_nested_fields_by_a_dot():
    a = items({"id": 1, "customer": {"email": "a@x"}})
    b = items({"id": 1, "customer": {"email": "b@x"}})
    assert compared({"keys": "id", "fields": "customer.email"}, a, b)["different"][0]["different"] == \
        ["customer.email"]



# The review of plan 32.

def test_a_field_named_with_a_dot_is_one_field():
    """I4: a flat export's "user.name"."""
    found = compared({"keys": "", "fields": ""}, items({"user.name": "Ada"}), items({"user.name": "Bob"}))
    assert found["different"][0]["different"] == ["user.name"]


def test_values_compare_as_the_keys_do():
    """M1: 42 is "42" (a CSV against an API), but true is not 1."""
    found = compared({"keys": "", "fields": ""}, items({"n": 42, "ok": True}), items({"n": "42", "ok": 1}))
    assert found["different"][0]["different"] == ["ok"]


def test_an_empty_key_pairs_with_nothing_and_only_in_b_keeps_b_s_order():
    """M2, M3."""
    a = items({"id": None, "v": 1}, {"id": 1})
    b = items({"id": 9}, {"id": None, "v": 1}, {"id": 8}, {"v": "none"})
    found = compared({"keys": "id", "fields": ""}, a, b)
    assert found["only_a"] == [{"id": None, "v": 1}, {"id": 1}]
    assert found["only_b"] == [{"id": 9}, {"id": None, "v": 1}, {"id": 8}, {"v": "none"}]
