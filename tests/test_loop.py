# SPDX-License-Identifier: AGPL-3.0-or-later
"""Loop in batches in the engine (spec 2026-11-29-flowyard-flow-control-design.md; plan 20, Task 3): the
steps after Batch run once for each batch, what comes back into Back is gathered and Done gives it;
each step of the body is recorded once, its batches together, with how many times it ran."""
from __future__ import annotations

from typing import Any, ClassVar

from flowyard import nodes
from flowyard.engine import walk
from flowyard.nodes.base import NodeType
from tests._engine import context, definition, edge, fields, node


def back(source, loop_id, output="main"):
    return {"from": source, "output": output, "to": loop_id, "input": "back"}


def numbers(*values):
    return [{"json": {"n": value}} for value in values]


def run(flow, items, **values):
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=items, context=context(**values.pop("context", {})),
                       on_step=records.append, **values)
    return outcome, {record.node_id: record for record in records}, records


LOOPED = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": 2}, 200),
                     node("a", "set", "Each", fields(("b", "{{ json.n }}!")), 400),
                     node("d", "noOp", "After", None, 600)],
                    [edge("m", "l"), edge("l", "a", "batch"), back("a", "l"), edge("l", "d", "done")])


def test_each_batch_runs_the_body_and_done_gives_what_came_back():
    outcome, steps, records = run(LOOPED, numbers(1, 2, 3, 4, 5))
    assert outcome.status == "success"
    assert (steps["l"].times, steps["a"].times, steps["d"].times) == (3, 3, 1)
    assert steps["a"].input_count == 5 and steps["a"].output_counts == {"main": 5}
    assert [one["json"]["b"] for one in steps["d"].input] == ["1!", "2!", "3!", "4!", "5!"]
    assert steps["l"].output_counts == {"batch": 5, "done": 5}
    assert [record.node_id for record in records] == ["m", "l", "a", "d"]
    assert [record.position for record in records] == [0, 1, 2, 3]


def test_with_no_way_back_done_gives_the_items_as_they_came():
    flow = definition(LOOPED["nodes"], [one for one in LOOPED["edges"] if one["input"] != "back"])
    _outcome, steps, _records = run(flow, numbers(1, 2, 3))
    assert [one["json"] for one in steps["d"].input] == [{"n": 1}, {"n": 2}, {"n": 3}] and steps["a"].times == 2


def test_a_body_with_if_runs_its_branches_in_each_batch():
    big = node("i", "if", "Big?", {"conditions": [{"left": "{{ json.n }}", "operator": "greater", "right": "2"}]}, 400)
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": 2}, 200), big,
                       node("t", "set", "Big", fields(("size", "big")), 600),
                       node("f", "set", "Small", fields(("size", "small")), 600, 200), node("d", "noOp", "After", None, 800)],
                      [edge("m", "l"), edge("l", "i", "batch"), edge("i", "t", "true"), edge("i", "f", "false"),
                       back("t", "l"), back("f", "l"), edge("l", "d", "done")])
    outcome, steps, _records = run(flow, numbers(1, 2, 3, 4, 5))
    assert outcome.status == "success"
    assert [(one["json"]["n"], one["json"]["size"]) for one in steps["d"].input] == \
        [(1, "small"), (2, "small"), (3, "big"), (4, "big"), (5, "big")]
    assert (steps["t"].times, steps["f"].times, steps["t"].output_counts, steps["f"].output_counts) == \
        (3, 3, {"main": 3}, {"main": 2})


def test_a_loop_inside_a_loop():
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Outer", {"batch_size": 2}, 200),
                       node("k", "loop", "Inner", {"batch_size": 1}, 400),
                       node("a", "set", "Each", fields(("b", "{{ json.n }}")), 600), node("d", "noOp", "After", None, 800)],
                      [edge("m", "l"), edge("l", "k", "batch"), edge("k", "a", "batch"), back("a", "k"),
                       back("k", "l", "done"), edge("l", "d", "done")])
    outcome, steps, records = run(flow, numbers(1, 2, 3, 4))
    assert outcome.status == "success" and steps["d"].input_count == 4
    assert (steps["l"].times, steps["k"].times, steps["a"].times) == (2, 4, 4)
    assert [record.node_id for record in records] == ["m", "l", "k", "a", "d"]


def test_no_items_no_batch():
    _outcome, steps, _records = run(LOOPED, [])
    assert "a" not in steps and steps["l"].times == 0 and steps["d"].status == "skipped"


def test_a_turned_off_loop_passes_its_items_to_done():
    flow = definition([dict(one, settings={"disabled": True}) if one["id"] == "l" else one for one in LOOPED["nodes"]],
                      LOOPED["edges"])
    _outcome, steps, _records = run(flow, numbers(1, 2))
    assert steps["l"].status == "skipped" and "a" not in steps and steps["d"].input_count == 2


def test_a_batch_size_out_of_range_fails_the_loop():
    flow = definition([dict(one, params={"batch_size": 0}) if one["id"] == "l" else one for one in LOOPED["nodes"]],
                      LOOPED["edges"])
    outcome, steps, _records = run(flow, numbers(1))
    assert (outcome.status, outcome.error_message, outcome.error_node_id) == ("error", "A batch has 1 to 10 000 items.", "l")
    assert steps["l"].status == "error"


def test_a_failure_in_a_batch_stops_the_run_with_the_loop_in_the_record():
    flow = definition([*LOOPED["nodes"][:2], node("a", "dateTime", "Each", {"operation": "format", "value": "{{ json.n }}x"}, 400),
                       LOOPED["nodes"][3]], LOOPED["edges"])
    outcome, steps, _records = run(flow, numbers(1, 2, 3))
    assert (outcome.status, outcome.error_node_id) == ("error", "a")
    assert steps["a"].status == "error" and steps["l"].status == "error" and "d" not in steps
    assert steps["l"].error["message"] == "The run stopped in batch {batch} of this loop."


class _Flag(NodeType):
    """A step for the test: it asks the run to stop."""
    type = "testFlag"
    label = "Flag"
    description = "Stops."
    group = "logic"
    params: ClassVar[list[dict[str, Any]]] = []
    flag: ClassVar[dict[str, bool]] = {"stop": False}

    @staticmethod
    def run_batch(ctx):
        _Flag.flag["stop"] = True
        return {"main": list(ctx.items)}


def test_cancel_stops_between_batches(monkeypatch):
    monkeypatch.setitem(nodes.REGISTRY, "testFlag", _Flag)
    _Flag.flag["stop"] = False
    flow = definition([*LOOPED["nodes"][:2], node("a", "testFlag", "Each", None, 400), LOOPED["nodes"][3]], LOOPED["edges"])
    outcome, steps, _records = run(flow, numbers(1, 2, 3, 4), context={"cancelled": lambda: _Flag.flag["stop"]})
    assert outcome.status == "canceled" and steps["a"].times == 1 and steps["l"].status == "error"


def test_a_run_to_a_step_of_the_body_or_after_the_loop():
    _outcome, steps, _records = run(LOOPED, numbers(1, 2, 3), stop_at="a")
    assert set(steps) == {"m", "l", "a"} and steps["a"].times == 2
    _outcome, steps, _records = run(LOOPED, numbers(1, 2, 3), stop_at="d")
    assert set(steps) == {"m", "l", "a", "d"} and steps["d"].input[0]["json"]["b"] == "1!"


def test_the_data_kept_of_a_body_step_stay_within_the_cap():
    _outcome, steps, _records = run(LOOPED, numbers(*range(40)), context={"store_bytes": 200})
    assert steps["a"].input_count == 40 and 0 < steps["a"].input_shown < 40 and len(steps["a"].input) == steps["a"].input_shown


def test_the_record_of_a_step_in_a_loop_says_what_its_items_were_made_of():
    """As one outside of a loop does: the numbers of the batches were left out, and the preview paired the items by their count (1.3.2)."""
    odd = {"conditions": [{"left": "{{ json.n % 2 }}", "operator": "equals", "right": "1"}], "combine": "all"}
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": 3}, 200), node("i", "if", "Odd", odd, 400), node("s", "sort", "Down", {"order": [{"field": "n", "direction": "desc"}]}, 400, 200),
                       node("o", "noOp", "Off", None, 400, 400, settings={"disabled": True}), node("a", "set", "New", fields(("b", "{{ json.n }}!")), 600), node("t", "aggregate", "All", {"mode": "items", "name": "rows"}, 600, 200)],
                      [edge("m", "l"), edge("l", "i", "batch"), edge("l", "s", "batch"), edge("l", "o", "batch"), edge("i", "a", "true"), edge("s", "t"), {**edge("a", "l"), "input": "back"}])
    _outcome, by_id, _records = run(flow, numbers(1, 2, 3, 4, 5, 6, 7, 8))
    assert by_id["i"].made_of == {"true": [0, 2, 4, 6], "false": [1, 3, 5, 7]}
    assert by_id["s"].made_of == {"main": [2, 1, 0, 5, 4, 3, 7, 6]}
    assert by_id["o"].made_of == {"main": "=="}  # turned off: each is that very item
    assert by_id["a"].made_of == {"main": "="} and by_id["a"].times == 3 and by_id["t"].made_of == {"main": [None] * 3}
    assert by_id["l"].made_of == {"batch": "==", "done": [0, 2, 4, 6]}
    # a batch nothing came of, and a record that is full: as many numbers as items it keeps
    _outcome, by_id, _records = run(flow, numbers(2, 4, 6, 1, 3, 5, 7), context={"store_bytes": 60})
    assert by_id["i"].made_of["true"] == [3, 4, 5, 6][:len(by_id["i"].outputs["true"])] and 0 < len(by_id["i"].outputs["true"]) < 4
    # one batch is as a loop never was
    _outcome, by_id, _records = run(flow, numbers(1, 2))
    assert by_id["i"].made_of == {"true": "=", "false": [1]} and by_id["l"].made_of["batch"] == "=="
