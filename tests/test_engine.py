# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rules of a run (design of runs, B1, B2; plan 12, Task 3) beyond the golden workflows: the
limits, the deadline and cancelling, retries, data JSON cannot hold, and what the engine refuses."""
from __future__ import annotations

import json
import math
import time
from datetime import UTC, datetime
from typing import ClassVar

import pytest

from flowyard import nodes
from flowyard.engine import StepFailed, items, walk
from flowyard.nodes.base import NodeType
from tests._engine import context, definition, edge, fields, node


def _run(flow, first=None, **overrides):
    records = []
    outcome = walk.run(flow, start_node_id=flow["nodes"][0]["id"], first_items=first or [{"json": {}}],
                       context=context(**overrides), on_step=records.append)
    return outcome, records


def _start_and_set():
    return definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("x", "1")), 200)],
                      [edge("m", "s")])


def test_a_step_with_more_than_100_000_items_is_too_much_data():
    outcome, records = _run(_start_and_set(), first=[{"json": {}}] * 100_001)
    assert (outcome.status, outcome.error_message, outcome.error_node_id) == ("error", walk.TOO_MUCH_DATA, "m")
    assert records[-1].status == "error" and records[-1].output_counts == {"main": 0}


def test_a_run_past_its_deadline_stops_as_an_error():
    outcome, records = _run(_start_and_set(), deadline=time.monotonic() - 1, max_minutes=3)
    assert (outcome.status, outcome.error_message, outcome.error_values) == ("error", walk.TOO_LONG, {"minutes": 3})
    assert records == []


def test_cancel_stops_between_steps():
    asked = []

    def cancelled():
        asked.append(1)
        return len(asked) > 1  # yes once the first step ran

    outcome, records = _run(_start_and_set(), cancelled=cancelled)
    assert outcome.status == "canceled" and [record.node_name for record in records] == ["Start"]


class Flaky(NodeType):
    """A step that fails its first attempts (a test-only type)."""
    type = "flaky"
    label = "Flaky"
    group = "action"
    params: ClassVar[list] = []
    failures: ClassVar[int] = 0

    @classmethod
    def run_item(cls, ctx, index, item):
        if Flaky.failures:
            Flaky.failures -= 1
            raise StepFailed("Not yet.")
        return {"main": [item]}


@pytest.fixture
def flaky(monkeypatch):
    monkeypatch.setitem(nodes.REGISTRY, "flaky", Flaky)
    return definition([node("m", "manualTrigger", "Start"),
                       node("f", "flaky", "Flaky", x=200, settings={"retry": {"max": 2, "wait_seconds": 7}})],
                      [edge("m", "f")])


def test_retry_tries_a_failed_item_again_after_its_wait(flaky):
    Flaky.failures, waits = 2, []
    outcome, records = _run(flaky, sleep=waits.append)
    assert outcome.status == "success" and sum(waits) == 14 and records[-1].output_counts == {"main": 1}
    assert all(wait <= 1 for wait in waits)  # a second at a time, so Cancel cuts it (review M1)


def test_retry_gives_up_after_its_attempts_and_says_which(flaky):
    Flaky.failures = 5
    outcome, records = _run(flaky)
    assert outcome.status == "error"
    assert records[-1].error == {"message": "Not yet.", "values": {}, "item": 0, "attempt": 3}


def test_an_unknown_step_or_start_is_an_error_with_its_sentence():
    flow = definition([node("m", "manualTrigger", "Start"), node("x", "nothingLikeThis", "X", x=200)], [edge("m", "x")])
    outcome, _records = _run(flow)
    assert (outcome.status, outcome.error_message, outcome.error_node_id) == ("error", walk.UNKNOWN_STEP, "x")
    outcome = walk.run(flow, start_node_id="gone", first_items=[{"json": {}}], context=context(), on_step=print)
    assert (outcome.status, outcome.error_message) == ("error", walk.NO_START)
    outcome = walk.run(flow, start_node_id="x", first_items=[{"json": {}}], context=context(), on_step=print)
    assert (outcome.status, outcome.error_message) == ("error", walk.NO_START)


def test_a_loop_is_an_error_before_any_step_runs():
    flow = definition([node("m", "manualTrigger", "Start"), node("a", "set", "A", x=200), node("b", "set", "B", x=400)],
                      [edge("m", "a"), edge("a", "b"), edge("b", "a")])
    outcome, records = _run(flow)
    assert (outcome.status, outcome.error_message, records) == ("error", walk.LOOP, [])


def test_data_json_cannot_hold_is_stored_and_shown():
    """Review Focus 1: bytes, a datetime, NaN and keys that are no text become JSON; too deep is refused."""
    when = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)
    data = items.to_data({"raw": b"caf\xc3\xa9\xff", "when": when, "nan": math.nan, 3: "three",
                          "set": {1}, "tuple": (1, 2)})
    assert data == {"raw": "café�", "when": "2026-01-02T03:04:00+00:00", "nan": None, "3": "three",
                    "set": [1], "tuple": [1, 2]}
    deep: dict = {}
    current = deep
    for _ in range(70):
        current["a"] = {}
        current = current["a"]
    with pytest.raises(StepFailed) as refused:
        items.to_data(deep)
    assert refused.value.message == items.TOO_DEEP
    outcome, records = _run(_start_and_set(), first=[{"json": {"raw": b"\x00\x01", "when": when}}])
    assert outcome.status == "success"
    json.dumps([record.input for record in records])  # every record is JSON
    assert records[0].outputs["main"][0]["json"] == {"raw": "\x00\x01", "when": "2026-01-02T03:04:00+00:00"}


def test_one_item_over_the_cap_is_counted_but_not_stored():
    """Review Focus 5."""
    big = [{"json": {"text": "x" * 5000}}]
    _outcome, records = _run(_start_and_set(), first=big, store_bytes=1000)
    assert (records[0].output_counts, records[0].outputs_shown, records[0].outputs) == ({"main": 1}, {"main": 0},
                                                                                        {"main": []})
    assert (records[1].input_count, records[1].input_shown, records[1].input) == (1, 0, [])


def test_records_carry_their_order_times_and_counts():
    _outcome, records = _run(_start_and_set(), first=[{"json": {"a": 1}}, {"json": {"a": 2}}])
    assert [(r.position, r.node_id, r.node_type, r.status) for r in records] == \
        [(0, "m", "manualTrigger", "success"), (1, "s", "set", "success")]
    assert (records[1].input_count, records[1].output_counts, records[1].outputs_shown) == (2, {"main": 2}, {"main": 2})
    assert records[1].started_at.tzinfo is not None and records[1].duration_ms >= 0


def test_the_files_of_an_item_reach_expressions_as_their_description():
    first = [{"json": {}, "binary": {"photo": {"id": "f9", "name": "a.png", "mime": "image/png", "size": 12,
                                               "sha256": "0" * 64}}}]
    flow = definition([node("m", "manualTrigger", "Start"),
                       node("s", "set", "Set", fields(("name", "{{ binary.photo.name }}"),
                                                      ("size", "{{ binary.photo.size }}")), 200)],
                      [edge("m", "s")])
    _outcome, records = _run(flow, first=first)
    out = records[1].outputs["main"][0]
    assert out["json"] == {"name": "a.png", "size": 12} and out["binary"]["photo"]["id"] == "f9"


def test_one_parameter_has_one_budget_for_all_its_expressions():
    """Review of plan 12, I2: each row's {{ }} had a budget of its own, so 200 rows of a million
    characters each took 574 MB; the rows of one parameter now share one."""
    rows = [(f"f{number}", "{{ 'x' * 999999 }}") for number in range(140)]
    flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(*rows), 200)], [edge("m", "s")])
    outcome, records = _run(flow)
    assert (outcome.status, outcome.error_message) == ("error", "The setting “{name_label}” could not be worked out: {detail}")
    assert "too much data" in outcome.error_values["detail"] and records[-1].error["item"] == 0


def test_a_failed_expression_names_the_parameter_as_the_window_does():
    """TODO: the message named the parameter by its name ("fields"); a value named *_label is a translation key, put
    into the reader's language when the message is read."""
    from flowyard import i18n

    flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("x", "{{ 1 / 0 }}")), 200)],
                      [edge("m", "s")])
    outcome, _records = _run(flow)
    assert outcome.error_values["name_label"] == "Fields"
    said = {language: i18n.translate_with(outcome.error_message, language, **outcome.error_values)
            for language in ("en", "cs")}
    assert said["en"].startswith("The setting “Fields” could not be worked out:")
    assert said["cs"].startswith("Nastavení „Pole“ nešlo vyhodnotit:"), said["cs"]


def test_what_an_expression_did_not_find_is_said_in_the_reader_s_language():
    """The owner, 28. 12.: the sentence was Czech only up to the colon, and what followed was meant for a programmer."""
    from flowyard import i18n

    for source, cs in (("{{ json.url.split('/') }}", "V datech není „url“."),
                       ("{{ regex_test('a', '(') }}", "Regulární výraz „(“ nešlo použít: ")):
        flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("x", source)), 200)], [edge("m", "s")])
        outcome, records = _run(flow)
        said = i18n.translate_with(outcome.error_message, "cs", **outcome.error_values)
        assert said.startswith(f"Nastavení „Pole“ nešlo vyhodnotit, výraz {source!r}: {cs}"), said
        assert records[-1].error["item"] == 0


class Counting(NodeType):
    """A step that counts the items it worked on (a test-only type)."""
    type = "countingStep"
    label = "Counting"
    group = "action"
    params: ClassVar[list] = []
    seen: ClassVar[int] = 0

    @classmethod
    def run_item(cls, ctx, index, item):
        Counting.seen += 1
        return [{"json": {"text": "x" * 1000}}]


def test_a_step_stops_at_the_item_that_passes_the_cap(monkeypatch):
    """Review of plan 12, I2: the size was measured after the whole output was built."""
    monkeypatch.setitem(nodes.REGISTRY, "countingStep", Counting)
    monkeypatch.setattr(walk, "MAX_BYTES", 10_000)
    Counting.seen = 0
    flow = definition([node("m", "manualTrigger", "Start"), node("c", "countingStep", "Count", x=200)], [edge("m", "c")])
    outcome, _records = _run(flow, first=[{"json": {}}] * 100)
    assert (outcome.status, outcome.error_message) == ("error", walk.TOO_MUCH_DATA)
    assert Counting.seen < 15


def test_cancel_and_the_deadline_cut_a_retry_wait(flaky):
    """Review of plan 12, M1: a retry waited up to 60 s a time whatever Cancel or the deadline said;
    and a step cut off between its items left no record."""
    Flaky.failures, waits = 5, []
    flaky["nodes"][1]["settings"]["retry"] = {"max": 5, "wait_seconds": 60}
    outcome, records = _run(flaky, sleep=waits.append, cancelled=lambda: len(waits) >= 3)
    assert outcome.status == "canceled" and sum(waits) <= 3 and all(wait <= 1 for wait in waits)
    assert records[-1].node_name == "Flaky" and records[-1].status == "error"
    assert records[-1].error["message"] == walk.STOPPED_HERE


class Ageing(NodeType):
    """A step whose every item takes 30 s of a made-up clock (a test-only type)."""
    type = "ageingStep"
    label = "Ageing"
    group = "action"
    params: ClassVar[list] = []
    now: ClassVar[list] = [0.0]

    @classmethod
    def run_item(cls, ctx, index, item):
        Ageing.now[0] += 30
        return [item]


def test_a_deadline_between_items_records_the_step_it_cut(monkeypatch):
    monkeypatch.setitem(nodes.REGISTRY, "ageingStep", Ageing)
    Ageing.now[0] = 0.0
    monkeypatch.setattr(walk.time, "monotonic", lambda: Ageing.now[0])
    flow = definition([node("m", "manualTrigger", "Start"), node("a", "ageingStep", "Ageing", x=200)], [edge("m", "a")])
    outcome, records = _run(flow, first=[{"json": {}}] * 5, deadline=50.0, max_minutes=1)
    assert (outcome.status, outcome.error_message, outcome.error_node_id) == ("error", walk.TOO_LONG, "a")
    assert records[-1].node_id == "a" and records[-1].status == "error"
    assert records[-1].error["message"] == walk.TOO_LONG and records[-1].input_count == 5


def test_a_step_gets_its_items_by_input_a_then_b(monkeypatch):
    """Plan 18, Task 3 (design 0.1, M15): StepContext.inputs by the connection's input; items is all of
    them in the order of the step's inputs, whatever the order of the connections."""
    class Join(NodeType):
        type = "testJoin"
        label = "Join"
        group = "data"
        inputs: ClassVar[tuple[str, ...]] = ("a", "b")

        @staticmethod
        def run_batch(ctx):
            return {"main": [{"json": {"a": [one["json"]["x"] for one in ctx.inputs["a"]],
                                       "b": [one["json"]["x"] for one in ctx.inputs["b"]],
                                       "all": [one["json"]["x"] for one in ctx.items]}}]}

    monkeypatch.setitem(nodes.REGISTRY, "testJoin", Join)
    flow = definition([node("m", "manualTrigger", "Start"), node("one", "set", "One", fields(("x", "1")), 200),
                       node("two", "set", "Two", fields(("x", "2")), 200, 100), node("j", "testJoin", "Join", None, 400)],
                      [edge("m", "one"), edge("m", "two"), {"from": "two", "output": "main", "to": "j", "input": "b"},
                       {"from": "one", "output": "main", "to": "j", "input": "a"}])
    outcome, records = _run(flow)
    assert outcome.status == "success"
    assert records[-1].outputs["main"][0]["json"] == {"a": ["1"], "b": ["2"], "all": ["1", "2"]}


def test_the_steps_say_the_labels_of_their_inputs_and_outputs():
    """Plan 18, Task 3: the editor draws them (IF's moved from App.vue)."""
    described = {step["type"]: step for step in nodes.describe()}
    assert described["if"]["output_labels"] == {"true": "true", "false": "false"}
    assert described["set"]["input_labels"] == {} and described["set"]["output_labels"] == {}


# -- run to a step, and the data of the last run (plan 19, Task 3) ------------------------------------------
def _branches():
    """Start → One → Two, and Start → Side: two branches."""
    return definition([node("m", "manualTrigger", "Start"), node("a", "set", "One", fields(("x", "1")), 200),
                       node("b", "set", "Two", fields(("y", "2")), 400), node("c", "set", "Side", fields(("z", "3")), 200, 200)],
                      [edge("m", "a"), edge("a", "b"), edge("m", "c")])


def _run_to(flow, stop_at, reuse=None):
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(), on_step=records.append,
                       stop_at=stop_at, reuse=reuse)
    return outcome, {record.node_id: record for record in records}


def test_a_run_to_a_step_walks_only_the_way_there_and_stops():
    outcome, records = _run_to(_branches(), "a")
    assert outcome.status == "success" and set(records) == {"m", "a"}
    assert records["a"].outputs["main"][0]["json"] == {"x": "1"}


def test_a_run_to_the_start_runs_the_start_alone_and_to_a_step_not_reached_is_refused():
    outcome, records = _run_to(_branches(), "m")
    assert outcome.status == "success" and set(records) == {"m"}
    lonely = _branches()
    lonely["nodes"].append(node("x", "set", "Lonely", fields(("q", "1")), 600, 400))
    outcome, records = _run_to(lonely, "x")
    assert (outcome.status, outcome.error_message, records) == ("error", walk.NOT_REACHED, {})


def test_the_data_of_steps_taken_from_the_last_run_go_on_without_running_them():
    taken = {"m": {"input": [], "outputs": {"main": [{"json": {"from": "call"}}]}},
             "a": {"input": [{"json": {"from": "call"}}], "outputs": {"main": [{"json": {"x": "kept"}}]}}}
    outcome, records = _run_to(_branches(), "b", reuse=taken)
    assert outcome.status == "success" and set(records) == {"m", "a", "b"}
    assert (records["m"].reused, records["a"].reused, records["b"].reused) == (True, True, False)
    assert records["a"].outputs["main"] == [{"json": {"x": "kept"}}]  # not run again: its own data
    assert records["b"].input == [{"json": {"x": "kept"}}] and records["b"].outputs["main"][0]["json"] == {"x": "kept", "y": "2"}


@pytest.mark.parametrize(("wanted", "given"), [("1", [{"n": 1}]), ("9", [])])
def test_a_run_gives_what_its_last_step_gave_also_when_that_is_nothing(wanted, given):
    """Audit of 24. 12.: Run another workflow got the items the called one's last Filter had just dropped."""
    keep = node("f", "filter", "Filter", {"conditions": [{"left": "{{ json.n }}", "operator": "equals", "right": wanted}]}, 200)
    after = node("s", "set", "After", {"fields": []}, 400)
    after["settings"] = {"disabled": True}  # turned off, it gives on what came; what got nothing is not the last one
    for steps, edges in (([keep], [edge("m", "f")]), ([keep, after], [edge("m", "f"), edge("f", "s")])):
        flow = definition([node("m", "manualTrigger", "Start"), *steps], edges)
        outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"n": 1}}], context=context(),
                           on_step=lambda record: None)
        assert outcome.status == "success" and [one["json"] for one in outcome.last_items] == given


def _condition(value):
    return {"conditions": [{"left": "{{ json.price }}", "operator": "greater", "right": value}]}


@pytest.mark.parametrize(("price", "edges", "given"), [
    # beside the result a branch that tells about a high price: on an ordinary day nothing goes through its Filter
    (3, [("m", "p"), ("p", "r"), ("p", "f"), ("f", "t")], "result"), (3000, [("m", "p"), ("p", "r"), ("p", "f"), ("f", "t")], "told"),
    (3, [("m", "p"), ("p", "r"), ("p", "f")], "result"),
    # the only way ends in a Filter that lets nothing through: neither the items before it nor the start's
    (3, [("m", "p"), ("p", "f"), ("f", "t")], None), (3, [("m", "f"), ("f", "t")], None),
    # an output with items and nothing after it is an end too
    (3, [("m", "p"), ("p", "i"), ("i", "t", "true")], "priced"), (3000, [("m", "p"), ("p", "i"), ("i", "t", "true")], "told")])
def test_a_run_gives_what_came_to_the_last_of_its_ends(price, edges, given):
    """Review of the audit's changes: the last step that ran gave nothing, but it was no end of the flow, and the caller
    of a workflow got nothing instead of its result."""
    named = {"m": node("m", "manualTrigger", "Start"), "p": node("p", "set", "Price", fields(("is", "priced")), 200),
             "r": node("r", "set", "Result", fields(("is", "result")), 400), "f": node("f", "filter", "Dear", _condition("1000"), 400, 200),
             "i": node("i", "if", "If", _condition("1000"), 400, 200), "t": node("t", "set", "Tell", fields(("is", "told")), 600, 200)}
    used = {one for connection in edges for one in connection[:2]}
    flow = definition([one for name, one in named.items() if name in used], [edge(*connection) for connection in edges])
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"price": price}}], context=context(),
                       on_step=lambda record: None)
    assert outcome.status == "success" and [one["json"]["is"] for one in outcome.last_items] == ([given] if given else [])


def test_a_loop_that_gives_nothing_is_the_last_step_too():
    drop = node("f", "filter", "Filter", {"conditions": [{"left": "{{ json.n }}", "operator": "equals", "right": "9"}]}, 400)
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {}, 200), drop],
                      [edge("m", "l"), edge("l", "f", "batch"), {**edge("f", "l"), "input": "back"}])
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"n": 1}}], context=context(),
                       on_step=lambda record: None)
    assert outcome.status == "success" and outcome.last_items == []
