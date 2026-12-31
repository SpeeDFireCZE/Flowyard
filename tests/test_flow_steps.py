# SPDX-License-Identifier: AGPL-3.0-or-later
"""The other steps of design 0.1 (spec 2026-11-29-flowyard-more-steps-design.md; plan 18, Tasks 4-5):
No operation, Stop and error, Filter, Switch, Wait and Merge, through the engine's walk."""
from __future__ import annotations

import time

from flowyard import definitions, nodes
from flowyard.engine import walk
from tests._engine import context, definition, edge, node


def _run(flow, first=None, **overrides):
    records = []
    outcome = walk.run(flow, start_node_id=flow["nodes"][0]["id"], first_items=first or [{"json": {}}],
                       context=context(**overrides), on_step=records.append)
    return outcome, {record.node_id: record for record in records}


def _items(*values, key="n"):
    return [{"json": {key: value}} for value in values]


def _after_start(step, edges=None, extra=()):
    return definition([node("m", "manualTrigger", "Start"), step, *extra], edges or [edge("m", step["id"])])


def _out(record, output="main"):
    return [item["json"] for item in record.outputs.get(output, [])]


def test_no_operation_passes_its_items_on():
    outcome, records = _run(_after_start(node("x", "noOp", "Nothing")), first=_items(1, 2))
    assert outcome.status == "success" and _out(records["x"]) == [{"n": 1}, {"n": 2}]


def test_stop_and_error_ends_the_run_with_its_words_whatever_on_error_says():
    stop = node("x", "stopAndError", "Stop", {"message": "Order {{ json.n }} has no price"}, settings={"on_error": "continue"})
    outcome, records = _run(_after_start(stop), first=_items(7, 8))
    assert (outcome.status, outcome.error_message, outcome.error_values, outcome.error_node_id) == \
        ("error", "Stopped with the error: {text}", {"text": "Order 7 has no price"}, "x")
    assert nodes.REGISTRY["stopAndError"].outputs == () and not nodes.REGISTRY["stopAndError"].settings_tab


def test_a_turned_off_stop_and_error_passes_nothing_and_stops_nothing():
    stop = node("x", "stopAndError", "Stop", {"message": "no"}, settings={"disabled": True})
    outcome, records = _run(_after_start(stop))
    assert outcome.status == "success" and records["x"].status == "skipped"


def test_filter_keeps_the_items_that_meet_its_conditions():
    rows = [{"left": "{{ json.n }}", "operator": "greater", "right": "2"}, {"left": "{{ json.n }}", "operator": "less", "right": "5"}]
    kept = _run(_after_start(node("x", "filter", "Filter", {"conditions": rows, "combine": "all"})), first=_items(1, 3, 4, 6))
    assert _out(kept[1]["x"]) == [{"n": 3}, {"n": 4}]
    either = _run(_after_start(node("x", "filter", "Filter", {"conditions": rows, "combine": "any"})), first=_items(1, 6))
    assert _out(either[1]["x"]) == [{"n": 1}, {"n": 6}]
    nothing = _run(_after_start(node("x", "filter", "Filter", {"conditions": [], "combine": "all"})), first=_items(1))
    assert _out(nothing[1]["x"]) == [{"n": 1}]  # no condition: every item is kept, as IF sends it to true


def test_switch_sends_an_item_to_its_first_equal_case_else_to_other():
    params = {"value": "{{ json.kind }}", "case1": "a", "case2": "", "case3": "b", "case4": "a"}
    outcome, records = _run(_after_start(node("x", "switch", "Switch", params)),
                            first=_items("a", "b", "c", "", key="kind"))
    assert outcome.status == "success"
    assert [_out(records["x"], name) for name in ("1", "2", "3", "4", "other")] == \
        [[{"kind": "a"}], [], [{"kind": "b"}], [], [{"kind": "c"}, {"kind": ""}]]
    assert nodes.REGISTRY["switch"].outputs_of(params) == ("1", "2", "3", "4", "other")  # four: before plan 53


def test_wait_waits_its_seconds_a_second_at_a_time_then_passes_its_items_on():
    slept = []
    outcome, records = _run(_after_start(node("x", "wait", "Wait", {"seconds": 3})), first=_items(1), sleep=slept.append)
    assert outcome.status == "success" and slept == [1.0, 1.0, 1.0] and _out(records["x"]) == [{"n": 1}]


def test_wait_is_cut_by_cancel_and_the_deadline():
    asked = []
    cancelled = _run(_after_start(node("x", "wait", "Wait", {"seconds": 300})), sleep=lambda _s: asked.append(1),
                     cancelled=lambda: len(asked) >= 2)
    assert cancelled[0].status == "canceled" and len(asked) == 2
    late = _run(_after_start(node("x", "wait", "Wait", {"seconds": 300})), deadline=time.monotonic() - 1, max_minutes=4)
    assert (late[0].status, late[0].error_message, late[0].error_values) == ("error", walk.TOO_LONG, {"minutes": 4})


def test_wait_takes_0_to_300_seconds():
    """0 too: a number that was worked out may say that there is nothing to wait for (review of plan 96)."""
    outcome, _ = _run(_after_start(node("x", "wait", "Wait", {"seconds": 301})))
    assert (outcome.status, outcome.error_message) == ("error", "Wait 0 to 300 seconds.")
    outcome, _ = _run(_after_start(node("x", "wait", "Wait", {"seconds": "{{ 0 }}"})))
    assert outcome.status == "success"


def test_the_new_steps_are_described_and_their_definitions_hold():
    described = {step["type"]: step for step in nodes.describe()}
    assert {"noOp", "stopAndError", "filter", "switch", "wait"} <= set(described)
    assert described["switch"]["output_labels"] == {"other": "Other"}
    assert described["stopAndError"]["settings_tab"] is False and described["filter"]["settings_tab"] is True
    flow = _after_start(node("x", "switch", "Switch", {"value": "{{ json.kind }}", "case1": "a"}),
                        [edge("m", "x"), edge("x", "y", "other")], extra=(node("y", "noOp", "Nothing", None, 400),))
    assert definitions.check(flow, full=True) == ([], [])


# -- Merge (plan 18, Task 5) -------------------------------------------------------------------------------
def _merged(params, a_items, b_items):
    """Merge with A's and B's items given straight (a step of the test feeds each input)."""
    from flowyard.nodes.base import StepContext

    step = nodes.REGISTRY["merge"]
    merge_node = node("j", "merge", "Merge", params)
    ctx = StepContext(node=merge_node, step=step, items=a_items + b_items, run=context(), steps={},
                      inputs={"a": a_items, "b": b_items})
    return [item["json"] for item in step.run_batch(ctx)["main"]]


def test_merge_appends_a_then_b():
    assert _merged({"mode": "append"}, _items(1, 2), _items(3)) == [{"n": 1}, {"n": 2}, {"n": 3}]
    assert _merged({"mode": "append"}, _items(1), []) == [{"n": 1}]


def test_merge_by_position_joins_the_nth_items_and_b_wins():
    a = [{"json": {"id": 1, "x": "a"}}, {"json": {"id": 2, "x": "a"}}, {"json": {"id": 3}}]
    b = [{"json": {"x": "b", "y": 1}}, {"json": {"y": 2}}]
    assert _merged({"mode": "position"}, a, b) == [{"id": 1, "x": "b", "y": 1}, {"id": 2, "x": "a", "y": 2}]


def test_merge_by_a_field_joins_with_the_first_partner_and_drops_the_lonely():
    a = [{"json": {"user": {"id": 1}, "a": True}}, {"json": {"user": {"id": 2}}}, {"json": {"other": 1}},
         {"json": {"user": {"id": [1, 2]}}}]
    b = [{"json": {"user": {"id": 1}, "b": 1}}, {"json": {"user": {"id": 1}, "b": 2}}, {"json": {"user": {"id": [1, 2]}, "b": 3}}]
    assert _merged({"mode": "field", "field": "user.id"}, a, b) == [
        {"user": {"id": 1}, "a": True, "b": 1}, {"user": {"id": [1, 2]}, "b": 3}]


def test_merge_with_every_match_and_those_without_a_partner():
    a, b = [{"json": {"id": 1, "a": 1}}, {"json": {"a": 2}}], [{"json": {"id": 1, "b": 1}}, {"json": {"id": "1", "b": 2}}, {"json": {"id": 3}}, {"json": {"b": 4}}]
    pairs = {"mode": "field", "field": "id"}
    assert _merged({**pairs, "matches": "all"}, a, b) == [{"id": 1, "a": 1, "b": 1}, {"id": "1", "a": 1, "b": 2}]
    assert _merged({**pairs, "unpaired": "a"}, a, b) == [{"id": 1, "a": 1, "b": 1}, {"a": 2}]
    assert _merged({**pairs, "unpaired": "b"}, a, b) == [{"id": 1, "a": 1, "b": 1}, {"id": "1", "b": 2}, {"id": 3}, {"b": 4}]
    assert _merged({**pairs, "matches": "all", "unpaired": "both"}, a, b) == [{"id": 1, "a": 1, "b": 1}, {"id": "1", "a": 1, "b": 2}, {"a": 2}, {"id": 3}, {"b": 4}]
    assert _merged({"mode": "position", "unpaired": "both"}, a, b)[2:] == [{"id": 3}, {"b": 4}] and len(_merged({"mode": "position", "unpaired": "a"}, a, b)) == 2
    assert _merged({"mode": "position", "unpaired": "a"}, b, a)[2:] == [{"id": 3}, {"b": 4}] and _merged({"mode": "append", "unpaired": "both"}, a[:1], []) == [{"id": 1, "a": 1}]


def test_merge_puts_objects_together_when_asked():
    a, b = [{"json": {"x": {"a": 1, "y": {"c": 1}}, "l": [1], "n": {"a": 1}}}], [{"json": {"x": {"b": 2, "y": {"d": 2}}, "l": [2], "n": None}}]
    assert _merged({"mode": "position"}, a, b) == [b[0]["json"]]
    assert _merged({"mode": "position", "objects": True}, a, b) == [{"x": {"a": 1, "b": 2, "y": {"c": 1, "d": 2}}, "l": [2], "n": None}]
    assert a[0]["json"]["x"] == {"a": 1, "y": {"c": 1}}  # the items that came stay as they were


def test_merge_by_a_field_needs_its_field():
    from flowyard.engine import StepFailed

    try:
        _merged({"mode": "field", "field": " "}, _items(1), _items(1))
    except StepFailed as failed:
        assert failed.message == "Name the field to join by."
    else:
        raise AssertionError("no error")


def test_merge_can_require_both_sides():
    assert _merged({"mode": "append", "require_both": True}, _items(1), []) == []
    assert _merged({"mode": "append", "require_both": True}, _items(1), _items(2)) == [{"n": 1}, {"n": 2}]


def test_merge_runs_after_a_skipped_side_with_what_the_other_gave():
    """Review Focus 2: the IF's false branch gets nothing (skipped); Merge still runs, with A's items."""
    rows = [{"left": "{{ json.n }}", "operator": "greater", "right": "0"}]
    flow = definition([node("m", "manualTrigger", "Start"), node("i", "if", "IF", {"conditions": rows}, 200),
                       node("t", "noOp", "Yes", None, 400), node("f", "noOp", "No", None, 400, 100),
                       node("j", "merge", "Merge", {"mode": "append"}, 600)],
                      [edge("m", "i"), edge("i", "t", "true"), edge("i", "f", "false"),
                       {"from": "t", "output": "main", "to": "j", "input": "a"},
                       {"from": "f", "output": "main", "to": "j", "input": "b"}])
    outcome, records = _run(flow, first=_items(1, 2))
    assert outcome.status == "success" and records["f"].status == "skipped"
    assert _out(records["j"]) == [{"n": 1}, {"n": 2}]
    assert definitions.check(flow, full=True) == ([], [])
    described = {step["type"]: step for step in nodes.describe()}
    assert described["merge"]["inputs"] == ["a", "b"] and described["merge"]["input_labels"] == {"a": "A", "b": "B"}


# -- the review of plan 18 ---------------------------------------------------------------------------------
def test_merge_by_a_field_compares_as_if_does():
    """I5: "42" from a form meets 42 from JSON; yes/no as IF reads them."""
    a = [{"json": {"id": "42", "x": 1}}, {"json": {"id": "true"}}]
    b = [{"json": {"id": 42, "y": 2}}, {"json": {"id": True, "y": 3}}]
    assert _merged({"mode": "field", "field": "id"}, a, b) == [{"id": 42, "x": 1, "y": 2}, {"id": True, "y": 3}]


def test_filter_without_conditions_keeps_every_item_whatever_it_combines():
    """M2: Any condition of none kept nothing."""
    kept = _run(_after_start(node("x", "filter", "Filter", {"conditions": [], "combine": "any"})), first=_items(1, 2))
    assert _out(kept[1]["x"]) == [{"n": 1}, {"n": 2}]


def test_wait_takes_its_seconds_as_text_too():
    """M13: as Respond to webhook takes its code."""
    slept = []
    outcome, _ = _run(_after_start(node("x", "wait", "Wait", {"seconds": "{{ '2' }}"})), sleep=slept.append)
    assert outcome.status == "success" and slept == [1.0, 1.0]


def test_the_steps_that_take_their_items_at_once_say_so():
    """M3: On error is for an item; a step of the whole batch fails as one (the window hides On error)."""
    described = {step["type"]: step for step in nodes.describe()}
    assert {kind for kind, step in described.items() if step["batch"]} == \
        {"noOp", "stopAndError", "wait", "merge", "respondToWebhook",
         "sort", "limit", "removeDuplicates", "aggregate", "summarize", "toFile", "runWorkflow",  # plans 19, 20: all items
         "formEnding", "notify",  # plan 29: one page for the send; plan 30: one message an execution
         "compare",  # plan 32: A's and B's items together
         "approval", "formWait", "readVariables", "writeVariable",  # plans 35, 36: one request, one read or write a run
         "code",  # plan 37: once for all items by default (For each item runs item by item)
         "packageOutput", "runPackage"}  # plan 38: a package's call takes the items together


def test_a_turned_off_step_passes_its_items_to_every_output():
    """The owner, 4. 12.: turned off, always to every output, not only the first - IF's true and false, every
    branch of Switch, each output of Compare."""
    items = _items(1, 2)
    for kind, params in (("if", {"conditions": []}), ("switch", {}), ("compare", {})):
        step = node("x", kind, "Off", params, settings={"disabled": True})
        outcome, records = _run(_after_start(step), first=items)
        assert outcome.status == "success" and records["x"].status == "skipped", kind
        for output in nodes.REGISTRY[kind].outputs_of(params):
            assert _out(records["x"], output) == [{"n": 1}, {"n": 2}], (kind, output)
