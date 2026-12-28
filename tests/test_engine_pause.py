# SPDX-License-Identifier: AGPL-3.0-or-later
"""A step may pause the walk and the walk resumes from its snapshot (plan 35, Task 1; spec
2026-12-04-flowyard-approval-design.md, 2)."""
from __future__ import annotations

import json
import time
from typing import Any, ClassVar

import pytest

from flowyard import nodes
from flowyard.engine import WaitForAnswer, pause, walk
from flowyard.nodes.base import NodeType
from tests._engine import context, definition, edge, fields, node
from tests._speed import slower


class _Asks(NodeType):
    """A step for the tests: it waits for an answer, then sends its items to yes."""
    type = "testAsks"
    label = "Asks"
    description = "Waits for an answer."
    group = "logic"
    outputs = ("yes", "no")
    params: ClassVar[list[dict[str, Any]]] = []

    @staticmethod
    def run_batch(ctx):
        if ctx.wake is None:
            ctx.kept["asked"] = True
            raise WaitForAnswer()
        assert ctx.kept == {"asked": True}
        return {"yes" if ctx.wake["reason"] == "answered" else "no": list(ctx.items)}


@pytest.fixture(autouse=True)
def _asks(monkeypatch):
    monkeypatch.setitem(nodes.REGISTRY, "testAsks", _Asks)


def _flow():
    return definition([node("m", "manualTrigger", "Start"),
                       node("f", "set", "Fetch", fields(("x", "41")), 200),
                       node("a", "testAsks", "Ask", None, 400),
                       node("after", "set", "After", fields(("y", "{{ steps['Fetch'][0].x }}")), 600)],
                      [edge("m", "f"), edge("f", "a"), edge("a", "after", "yes")])


def _run(flow, resume=None):
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"q": 1}}], context=context(),
                       on_step=records.append, resume=resume)
    return outcome, records


def test_a_step_that_waits_pauses_the_walk():
    outcome, records = _run(_flow())
    assert outcome.status == "waiting" and outcome.paused["node_id"] == "a"
    assert [record.node_id for record in records] == ["m", "f"]
    assert outcome.paused["kept"] == {"asked": True}


def test_a_resumed_walk_goes_on_from_the_step():
    paused = _run(_flow())[0].paused
    outcome, records = _run(_flow(), {"paused": json.loads(json.dumps(paused)), "wake": {"reason": "answered"}})
    assert outcome.status == "success"
    assert [record.node_id for record in records] == ["a", "after"]
    assert records[0].outputs["yes"] == [{"json": {"q": 1, "x": "41"}}]


def test_a_resumed_walk_sees_the_earlier_steps_by_name():
    paused = _run(_flow())[0].paused
    outcome, records = _run(_flow(), {"paused": paused, "wake": {"reason": "answered"}})
    assert records[-1].outputs["main"][0]["json"]["y"] == "41"
    assert outcome.last_items[0]["json"]["y"] == "41"


def test_a_branch_after_the_waiting_step_in_order_waits_with_it():
    flow = _flow()
    flow["nodes"].append(node("side", "set", "Side", fields(("z", "1")), 800, 300))
    flow["edges"].append(edge("f", "side"))
    outcome, records = _run(flow)
    assert outcome.status == "waiting" and "side" not in [record.node_id for record in records]
    _outcome, after = _run(flow, {"paused": outcome.paused, "wake": {"reason": "answered"}})
    assert [record.node_id for record in after].count("side") == 1


def test_too_large_a_snapshot_fails_the_step(monkeypatch):
    monkeypatch.setattr(pause, "MAX_BYTES", 100)
    outcome, records = _run(_flow())
    assert outcome.status == "error" and outcome.error_message == pause.TOO_MUCH_TO_WAIT
    assert records[-1].node_id == "a" and records[-1].status == "error"


def test_a_loop_before_the_waiting_step_is_not_walked_again():
    """Review of plans 34-36, C1: a Loop that finished before the pause gave its Done again, and its body nothing."""
    back = {"from": "b", "output": "main", "to": "l", "input": "back"}
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": 2}, 200),
                       node("b", "set", "Body", fields(("x", "1")), 400), node("a", "testAsks", "Ask", None, 600),
                       node("after", "set", "After", fields(("y", "2")), 800)],
                      [edge("m", "l"), edge("l", "b", "batch"), back, edge("l", "a", "done"), edge("a", "after", "yes")])

    def run(resume=None):
        records = []
        outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"q": number}} for number in range(3)],
                           context=context(), on_step=records.append, resume=resume)
        return outcome, records

    paused = run()[0].paused
    outcome, records = run({"paused": json.loads(json.dumps(paused)), "wake": {"reason": "answered"}})
    assert outcome.status == "success" and [record.node_id for record in records] == ["a", "after"]
    assert len(records[-1].outputs["main"]) == 3


def test_a_step_of_a_loop_is_read_after_the_pause_as_before_it():
    """An IF that got nothing in one batch counted as turned off for good, so only its first output was read then
    (review of the audit's changes)."""
    known = node("f", "filter", "Known", {"conditions": [{"left": "{{ json.q }}", "operator": "greater", "right": "1"}]}, 200, 200)
    which = node("w", "if", "Which", {"conditions": [{"left": "{{ json.q % 2 }}", "operator": "equals", "right": "0"}]}, 300, 200)
    read = fields(("read", "{{ steps['Which'] | map(attribute='q') | list }}"))
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": 2}, 100), known, which,
                       node("x", "set", "Before", read, 200), node("a", "testAsks", "Ask", None, 300), node("e", "set", "After", read, 400)],
                      [edge("m", "l"), edge("l", "f", "batch"), edge("f", "w"), edge("l", "x", "done"), edge("x", "a"), edge("a", "e", "yes")])

    def run(resume=None):
        records = []
        outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"q": number}} for number in range(4)],
                           context=context(), on_step=records.append, resume=resume)
        return outcome, records[-1].outputs["main"][0]["json"]["read"]

    paused, before = run()
    _outcome, after = run({"paused": json.loads(json.dumps(paused.paused)), "wake": {"reason": "answered"}})
    assert before == after == [2, 3]


def test_the_snapshot_keeps_sets_as_lists():
    """Review of plans 34-36, minor: a set in kept became its text through JSON."""
    made = pause.snapshot(walk._Walk(_flow(), context(), lambda _record: None), "a", {"sent": {"ntfy", "email"}})
    assert made["kept"] == {"sent": ["email", "ntfy"]}


def test_a_run_of_many_loops_waits_at_once():
    """The bodies of all loops were worked out again for each step: a run of 249 loops held everybody for nine seconds."""
    steps, ways, before = [node("m", "manualTrigger", "Start")], [], ("m", "main")
    for number in range(249):
        steps += [node(f"l{number}", "loop", f"Each {number}", {"batch_size": 10}, number * 10), node(f"s{number}", "noOp", f"In {number}", None, number * 10 + 5)]
        ways += [edge(before[0], f"l{number}", before[1]), edge(f"l{number}", f"s{number}", "batch"), {**edge(f"s{number}", f"l{number}"), "input": "back"}]
        before = (f"l{number}", "done")
    steps.append(node("a", "testAsks", "Ask", None, 9000))
    began = time.monotonic()
    outcome = walk.run(definition(steps, [*ways, edge(before[0], "a", before[1])]), start_node_id="m", first_items=[{"json": {}}], context=context(), on_step=lambda _record: None)
    assert outcome.status == "waiting" and time.monotonic() - began < 3 * slower()
