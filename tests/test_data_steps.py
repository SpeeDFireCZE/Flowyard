# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of data (spec 2026-11-29-flowyard-run-to-a-step-and-data-steps-design.md; plan 19, Tasks
4-6), through the engine's walk."""
from __future__ import annotations

import time
from datetime import datetime

import pytest

from flowyard import definitions, nodes
from flowyard.engine import walk
from tests._engine import context, definition, edge, node
from tests._speed import slower


def run_step(step, items, **overrides):
    flow = definition([node("m", "manualTrigger", "Start"), step], [edge("m", step["id"])])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=items, context=context(**overrides), on_step=records.append)
    record = {r.node_id: r for r in records}.get(step["id"])
    return outcome, [item["json"] for item in record.outputs.get("main", [])] if record else []


def rows(*values, **more):
    return [{"json": value} for value in values]


# -- Task 4 -------------------------------------------------------------------------------------------------
def test_sort_by_fields_numbers_as_numbers_texts_by_letters_empties_last():
    items = rows({"n": 10, "s": "b"}, {"n": 9, "s": "B"}, {"s": "a"}, {"n": "2", "s": "c"}, {"n": 10, "s": "a"})
    _, out = run_step(node("x", "sort", "Sort", {"field1": "n", "direction1": "asc", "field2": "s", "direction2": "desc"}), items)
    assert out == [{"n": "2", "s": "c"}, {"n": 9, "s": "B"}, {"n": 10, "s": "b"}, {"n": 10, "s": "a"}, {"s": "a"}]
    _, out = run_step(node("x", "sort", "Sort", {"field1": "n", "direction1": "desc"}), items)
    assert [one.get("n") for one in out] == [10, 10, 9, "2", None]


def test_limit_keeps_the_first_or_the_last():
    items = rows(*({"n": n} for n in range(5)))
    assert run_step(node("x", "limit", "Limit", {"count": 2, "keep": "first"}), items)[1] == [{"n": 0}, {"n": 1}]
    assert run_step(node("x", "limit", "Limit", {"count": 2, "keep": "last"}), items)[1] == [{"n": 3}, {"n": 4}]
    outcome, _ = run_step(node("x", "limit", "Limit", {"count": 0}), items)
    assert (outcome.status, outcome.error_message) == ("error", "Keep 1 to 100 000 items.")


def test_remove_duplicates_by_all_fields_or_by_some():
    items = rows({"a": 1, "b": 2}, {"b": 2, "a": 1}, {"a": 1, "b": 3}, {"a": 2, "c": {"x": 1}}, {"a": 2, "c": {"x": 1}})
    _, out = run_step(node("x", "removeDuplicates", "Unique", {"compare": "all"}), items)
    assert out == [{"a": 1, "b": 2}, {"a": 1, "b": 3}, {"a": 2, "c": {"x": 1}}]
    _, out = run_step(node("x", "removeDuplicates", "Unique", {"compare": "fields", "fields": "a, c.x"}), items)
    assert out == [{"a": 1, "b": 2}, {"a": 2, "c": {"x": 1}}]


def test_rename_fields_with_dots_for_depth():
    items = rows({"name": "Ada", "address": {"town": "Brno"}, "keep": 1})
    pairs = [{"name": "name", "value": "full_name"}, {"name": "address.town", "value": "city"},
             {"name": "missing", "value": "x"}]
    _, out = run_step(node("x", "renameKeys", "Rename", {"pairs": pairs}), items)
    assert out == [{"full_name": "Ada", "address": {}, "keep": 1, "city": "Brno"}]


def test_the_steps_of_task_4_are_described_and_hold():
    described = {step["type"]: step for step in nodes.describe()}
    assert {"sort", "limit", "removeDuplicates", "renameKeys"} <= set(described)
    flow = definition([node("m", "manualTrigger", "Start"), node("x", "limit", "Limit", {"count": 3}, 200)], [edge("m", "x")])
    assert definitions.check(flow, full=True) == ([], [])


# -- Task 5 -------------------------------------------------------------------------------------------------
def test_split_out_makes_an_item_of_each_element():
    items = rows({"order": 7, "lines": [{"sku": "a"}, {"sku": "b"}], "tags": ["x", "y"]})
    _, out = run_step(node("x", "splitOut", "Split", {"field": "lines", "keep_other": True}), items)
    assert out == [{"order": 7, "tags": ["x", "y"], "sku": "a"}, {"order": 7, "tags": ["x", "y"], "sku": "b"}]
    _, out = run_step(node("x", "splitOut", "Split", {"field": "tags", "keep_other": False}), items)
    assert out == [{"tags": "x"}, {"tags": "y"}]
    outcome, _ = run_step(node("x", "splitOut", "Split", {"field": "order"}), items)
    assert (outcome.status, outcome.error_message) == ("error", "The field “{field}” holds no list.")


def test_aggregate_puts_all_items_into_one():
    items = rows({"a": 1, "b": "x"}, {"a": 2}, {"b": "y"})
    _, out = run_step(node("x", "aggregate", "All", {"mode": "items", "name": "rows"}), items)
    assert out == [{"rows": [{"a": 1, "b": "x"}, {"a": 2}, {"b": "y"}]}]
    _, out = run_step(node("x", "aggregate", "All", {"mode": "fields", "fields": "a, b"}), items)
    assert out == [{"a": [1, 2], "b": ["x", "y"]}]


def test_summarize_groups_and_counts_sums_averages_and_joins():
    items = rows({"city": "Brno", "amount": 10, "who": "Ada"}, {"city": "Praha", "amount": "5"},
                 {"city": "Brno", "amount": 20, "who": "Bob"}, {"amount": 1})
    params = {"group_by": "city", "operation1": "count", "operation2": "sum", "field2": "amount",
              "operation3": "join", "field3": "who"}
    _, out = run_step(node("x", "summarize", "Sum", params), items)
    assert out == [{"city": "Brno", "count": 2, "sum_amount": 30, "join_who": "Ada, Bob"},
                   {"city": "Praha", "count": 1, "sum_amount": 5, "join_who": ""},
                   {"city": None, "count": 1, "sum_amount": 1, "join_who": ""}]
    _, out = run_step(node("x", "summarize", "Sum", {"operation1": "average", "field1": "amount",
                                                     "operation2": "min", "field2": "amount", "operation3": "max",
                                                     "field3": "amount"}), items)
    assert out == [{"average_amount": 9, "min_amount": 1, "max_amount": 20}]


# -- Task 6 -------------------------------------------------------------------------------------------------
def date(params, value=None, **json):
    return run_step(node("x", "dateTime", "Date", params), rows({"when": value, **json}))


def test_date_and_time_now_format_and_read():
    assert date({"operation": "now", "zone": "UTC", "into": "at"})[1][0]["at"] == "2026-11-28T12:00:00+00:00"
    _, out = date({"operation": "format", "value": "{{ json.when }}", "pattern": "DD.MM.YYYY HH:mm", "zone": "Europe/Prague",
                   "into": "shown"}, "2026-01-31T10:00:00Z")
    assert out[0]["shown"] == "31.01.2026 11:00"
    _, out = date({"operation": "parse", "value": "{{ json.when }}", "pattern": "DD.MM.YYYY HH:mm", "zone": "UTC",
                   "into": "iso"}, "31.12.2026 23:59")
    assert out[0]["iso"] == "2026-12-31T23:59:00+00:00"


def test_date_and_time_add_subtract_and_difference():
    _, out = date({"operation": "add", "value": "{{ json.when }}", "amount": 1, "unit": "months", "zone": "UTC",
                   "into": "next"}, "2026-01-31T00:00:00+00:00")
    assert out[0]["next"] == "2026-02-28T00:00:00+00:00"  # the end of a shorter month
    _, out = date({"operation": "subtract", "value": "{{ json.when }}", "amount": 2, "unit": "hours", "zone": "UTC",
                   "into": "before"}, "2026-01-01T01:00:00Z")
    assert out[0]["before"] == "2025-12-31T23:00:00+00:00"
    _, out = date({"operation": "difference", "value": "{{ json.when }}", "second": "{{ json.other }}", "unit": "days",
                   "zone": "UTC", "into": "days"}, "2026-01-01", other="2026-03-01")
    assert out[0]["days"] == 59


@pytest.mark.parametrize(("given", "read"), [
    ("Sun, 27 Dec 2026 23:30:00 -0500", "2026-12-28T04:30:00+00:00"), ("27 Dec 2026 23:30 GMT", "2026-12-27T23:30:00+00:00"),
    ("Sun, 27 Dec 2026 23:30:00 -0000", "2026-12-27T23:30:00+00:00"), ("Sun, 27 Dec 2026 23:30:00", "2026-12-27T22:30:00+00:00")])
def test_the_date_of_a_feed_or_a_mail_is_read(given, read):
    """RFC 2822's way of a date, which pubDate of a feed has (review of plan 89)."""
    _, out = date({"operation": "add", "value": "{{ json.when }}", "amount": 0, "unit": "hours", "zone": "Europe/Prague", "into": "at"}, given)
    assert datetime.fromisoformat(out[0]["at"]) == datetime.fromisoformat(read)


def test_date_and_time_says_what_it_cannot_read():
    for odd in ("Sun, 27 Dec 2026 10:00:00 JST", "Sun, 27 Dec 2026 10:00:00 PM", "10 EUR", "Mon", "Sun, 27 Dec 2026", "Sun, 27 Dec 2026 25:30:00 GMT", "1 2 3 4 5", "\x00", "Sun, 99999999999999 Dec 2026 1:1 GMT"):
        assert date({"operation": "format", "value": "{{ json.when }}", "zone": "UTC"}, odd)[0].error_message == "“{value}” is no date.", odd
    outcome, _ = date({"operation": "format", "value": "{{ json.when }}", "zone": "UTC"}, "tomorrow-ish")
    assert (outcome.status, outcome.error_message) == ("error", "“{value}” is no date.")
    outcome, _ = date({"operation": "now", "zone": "Mars/Base"})
    assert (outcome.status, outcome.error_message) == ("error", "The time zone “{zone}” is unknown.")


def crypto(params, **json):
    return run_step(node("x", "crypto", "Crypto", params), rows(json))


def test_cryptography_hashes_hmac_and_base64_against_known_values():
    assert crypto({"operation": "hash", "algorithm": "sha256", "value": "abc", "into": "h"})[1][0]["h"] == \
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert crypto({"operation": "hash", "algorithm": "md5", "value": "abc", "into": "h"})[1][0]["h"] == \
        "900150983cd24fb0d6963f7d28e17f72"
    assert crypto({"operation": "hmac", "algorithm": "sha256", "secret": "key",
                   "value": "The quick brown fox jumps over the lazy dog", "into": "h"})[1][0]["h"] == \
        "f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8"
    assert crypto({"operation": "hash", "algorithm": "sha1", "value": "abc", "encoding": "base64", "into": "h"})[1][0]["h"] == \
        "qZk+NkcGgWq6PiVxeFDCbJzQ2J0="
    assert crypto({"operation": "base64_encode", "value": "hi", "into": "b"})[1][0]["b"] == "aGk="
    assert crypto({"operation": "base64_decode", "value": "aGk=", "into": "b"})[1][0]["b"] == "hi"
    outcome, _ = crypto({"operation": "base64_decode", "value": "!!!", "into": "b"})
    assert (outcome.status, outcome.error_message) == ("error", "This is no Base64.")


def test_cryptography_uuid_and_random_text():
    import re

    assert re.fullmatch(r"[0-9a-f-]{36}", crypto({"operation": "uuid", "into": "id"})[1][0]["id"])
    text = crypto({"operation": "random", "length": 20, "into": "r"})[1][0]["r"]
    assert len(text) == 20 and text.isalnum()


# -- the review of plan 19 ---------------------------------------------------------------------------------
def test_sort_puts_empties_last_both_ways_and_reads_nan_as_text():
    """I5: null and "" are empties; "Nan", "inf" are names, not numbers."""
    items = rows({"n": None}, {"n": ""}, {"n": 9}, {"n": 5}, {"n": "Nan"}, {"n": 1}, {"n": "inf"})
    _, out = run_step(node("x", "sort", "Sort", {"field1": "n", "direction1": "desc"}), items)
    assert [one["n"] for one in out] == ["Nan", "inf", 9, 5, 1, None, ""]
    _, out = run_step(node("x", "sort", "Sort", {"field1": "n", "direction1": "asc"}), items)
    assert [one["n"] for one in out] == [1, 5, 9, "inf", "Nan", None, ""]


def test_hours_go_by_the_clock_across_a_change_of_summer_time():
    """I6: Prague moves its clocks on 29. 3. 2026 at 2:00; hours are real hours, days stay calendar days."""
    _, out = date({"operation": "difference", "value": "2026-03-29T00:00", "second": "2026-03-29T04:00",
                   "unit": "hours", "zone": "Europe/Prague", "into": "h"})
    assert out[0]["h"] == 3
    _, out = date({"operation": "add", "value": "2026-03-29T00:30", "amount": 3, "unit": "hours",
                   "zone": "Europe/Prague", "into": "t"})
    assert out[0]["t"] == "2026-03-29T04:30:00+02:00"
    _, out = date({"operation": "add", "value": "2026-03-28T12:00", "amount": 1, "unit": "days",
                   "zone": "Europe/Prague", "into": "t"})
    assert out[0]["t"] == "2026-03-29T12:00:00+02:00"
    _, out = date({"operation": "difference", "value": "2026-03-01", "second": "2026-04-01", "unit": "days",
                   "zone": "Europe/Prague", "into": "d"})
    assert out[0]["d"] == 31


def test_seconds_since_1970_as_text_or_in_milliseconds():
    assert date({"operation": "format", "value": "1764400000", "zone": "UTC", "into": "t"})[1][0]["t"] == "2025-11-29T07:06:40+00:00"
    assert date({"operation": "format", "value": "{{ 1764400000000 }}", "zone": "UTC", "into": "t"})[1][0]["t"] == \
        "2025-11-29T07:06:40+00:00"
    outcome, _ = date({"operation": "format", "value": "{{ 10 ** 30 }}", "zone": "UTC"})
    assert (outcome.status, outcome.error_message) == ("error", "“{value}” is no date.")


def test_fields_of_the_same_name_at_different_depths_keep_their_paths():
    items = rows({"a": {"id": 1}, "b": {"id": 2}})
    _, out = run_step(node("x", "aggregate", "All", {"mode": "fields", "fields": "a.id, b.id"}), items)
    assert out == [{"a.id": [1], "b.id": [2]}]
    _, out = run_step(node("x", "summarize", "Sum", {"group_by": "a.id", "operation1": "sum", "field1": "b.id"}), items)
    assert out == [{"a.id": 1, "sum_b.id": 2}]


def test_an_amount_too_big_for_a_date_is_a_step_error():
    for unit in ("hours", "days", "years"):
        outcome, _ = date({"operation": "add", "value": "2026-01-01", "amount": "{{ 10 ** 20 }}", "unit": unit,
                           "zone": "UTC", "into": "t"})
        assert (outcome.status, outcome.error_message) == ("error", "The date would be out of range.")


MANY = ",".join(f"name {number}" for number in range(1500))  # none of them is there
WIDE = [{"json": {f"field {place} ": row for place in range(20)}} for row in range(4000)]
ROWS = [{"operation": "sum", "field": f"name {number}"} for number in range(10)]


@pytest.mark.parametrize(("kind", "params", "inputs"), [
    ("removeDuplicates", {"compare": "fields", "fields": MANY}, ("main",)),
    ("aggregate", {"mode": "fields", "fields": MANY}, ("main",)),
    ("summarize", {"group_by": MANY, "sums": ROWS}, ("main",)),
    ("compare", {"keys": MANY, "fields": ""}, ("a", "b")),
    ("compare", {"keys": "", "fields": MANY}, ("a", "b")),
])
def test_a_step_that_counts_for_long_ends_when_it_is_stopped(kind, params, inputs):
    """It looked at the stop only behind all of them, for half an hour and more: its run was ended without it, and an editor could leave a
    hundred such threads behind, each taking the time of the pages (security review of 30. 12. 2026)."""
    assert _stopped(kind, params, inputs, WIDE)


FEW = [{"json": {**{f"n{number}": 1 for number in range(5000)}, "names": ",".join(f"n{number}" for number in range(5000))}},
       {"json": {f"field {number} ": 1 for number in range(5000)}}]
DEEP = ("x" * 4000 + ".") * 190 + "y"  # its parts are put together in every way there is


@pytest.mark.parametrize(("kind", "params", "inputs", "items"), [
    ("removeDuplicates", {"compare": "fields", "fields": "{{ json.names }}"}, ("main",), FEW),
    ("compare", {"keys": "", "fields": "{{ json.names }}"}, ("a", "b"), FEW),
    ("summarize", {"group_by": "", "sums": [{"operation": "count", "field": DEEP}]}, ("main",), [{"json": {DEEP: 1}}, *({"json": {"b": 1}} for _ in range(400))]),
    ("merge", {"mode": "field", "field": DEEP}, ("a", "b"), [{"json": {DEEP: 1}}, *({"json": {"b": 1}} for _ in range(400))]),
], ids=["removeDuplicates", "compare", "summarize", "merge"])
def test_a_step_that_counts_over_few_wide_items_ends_too(kind, params, inputs, items):
    """It looked at every fiftieth item, and each took minutes (second look at the security fixes, 31. 12. 2026)."""
    assert _stopped(kind, params, inputs, items)


def _stopped(kind, params, inputs, items):
    """Whether the step ends soon after its run was stopped, half a second behind its beginning."""
    step = node("x", kind, "Counts", params)
    edges = [{**edge("m", "x"), "input": name} for name in inputs]
    begun = time.monotonic()
    outcome = walk.run(definition([node("m", "manualTrigger", "Start"), step], edges), start_node_id="m", first_items=items,
                       context=context(cancelled=lambda: time.monotonic() - begun > 0.5), on_step=lambda _record: None)
    return outcome.status == "canceled" and time.monotonic() - begun < 5 * slower()
