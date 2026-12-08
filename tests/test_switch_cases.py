# SPDX-License-Identifier: AGPL-3.0-or-later
"""Switch's cases (plan 53: its own number of them; plan 66: rows, up to 25, each with an id of its own that is its
output): the outputs are the cases' ids and Other, so a case keeps its connections while others are added, removed or
moved; a Switch of version 1 (a count and case1-case10) keeps its outputs 1-10."""
from __future__ import annotations

from flowyard import definitions, nodes
from flowyard.engine import walk
from tests._engine import context, definition, edge, node

SWITCH = nodes.REGISTRY["switch"]


def _cases(*ids):
    return [{"id": one, "value": f"k{one}"} for one in ids]


def _switch(cases):
    made = node("x", "switch", "Switch", {"value": "{{ json.kind }}", "cases": cases})
    made["type_version"] = 2
    return made


def test_the_cases_ids_are_its_outputs():
    assert SWITCH.outputs_of({"cases": _cases("2", "7")}) == ("2", "7", "other")
    assert SWITCH.outputs_of({}) == ("1", "2", "3", "4", "other")  # its default: four cases
    assert nodes.REGISTRY["if"].outputs_of({}) == nodes.REGISTRY["if"].outputs  # a step without cases: all of them
    described = next(one for one in nodes.describe() if one["type"] == "switch")
    assert described["counted_outputs"] == "cases"
    cases = next(param for param in described["params"] if param["name"] == "cases")
    assert (cases["kind"], cases["max"], cases["ids"]) == ("rows", 25, True)


def test_rows_without_an_id_of_digits_give_no_output():
    assert SWITCH.outputs_of({"cases": [{"value": "a"}, {"id": "x", "value": "b"}, {"id": "3", "value": "c"}]}) == \
        ("3", "other")
    assert SWITCH.outputs_of({"cases": "4"}) == ("1", "2", "3", "4", "other")  # no rows: its default


def test_an_edge_from_a_case_it_does_not_have_is_a_problem():
    flow = definition([node("m", "manualTrigger", "Start"), _switch(_cases("1", "6")), node("n", "noOp", "Next")],
                      [edge("m", "x"), {"from": "x", "output": "6", "to": "n", "input": "main"}])
    assert not [one for one in definitions.check(flow, full=True)[0] if one.node_id == "x"]
    flow["nodes"][1]["params"]["cases"] = _cases("1", "5")
    assert [one.message for one in definitions.check(flow, full=True)[0] if one.node_id == "x"] == \
        [definitions.UNKNOWN_OUTPUT]


def test_an_item_goes_to_its_case_s_output_and_only_its_outputs_are_recorded():
    flow = definition([node("m", "manualTrigger", "Start"), _switch(_cases("2", "7", "3"))], [edge("m", "x")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"kind": k}} for k in ("k7", "k9", "k2")],
                       context=context(), on_step=records.append)
    switch = next(record for record in records if record.node_id == "x")
    assert outcome.status == "success" and list(switch.outputs) == ["2", "7", "3", "other"]
    assert [[item["json"]["kind"] for item in switch.outputs[name]] for name in ("2", "7", "other")] == \
        [["k2"], ["k7"], ["k9"]]


def test_a_switch_of_version_1_keeps_its_outputs_and_connections():
    old = node("x", "switch", "Switch", {"value": "{{ json.kind }}", "cases": "6", "case6": "k6"})
    flow = definition([node("m", "manualTrigger", "Start"), old, node("n", "noOp", "Next")],
                      [edge("m", "x"), {"from": "x", "output": "6", "to": "n", "input": "main"}])
    assert not [one for one in definitions.check(flow, full=True)[0] if one.node_id == "x"]
    records = []
    walk.run(flow, start_node_id="m", first_items=[{"json": {"kind": "k6"}}], context=context(), on_step=records.append)
    assert [record.node_id for record in records] == ["m", "x", "n"]


def test_a_run_refuses_a_pin_of_a_case_the_switch_does_not_have():
    """M10: as the definition refuses an edge from it."""
    from flowyard.projects import Invalid
    from flowyard.runs import service

    flow = definition([node("m", "manualTrigger", "Start"), _switch(_cases("1", "2"))], [edge("m", "x")])
    assert service._pins(flow, {"x": {"2": [{"json": {}}]}})
    try:
        service._pins(flow, {"x": {"3": [{"json": {}}]}})
    except Invalid:
        pass
    else:
        raise AssertionError("a pin of case 3 of a Switch of the cases 1 and 2 was taken")


def test_a_failed_item_of_a_switch_with_continue_goes_to_its_first_case_as_before():  # review of plans 64-67, I1
    """On error Continue sends the item that failed to the step's first output: case 1 in 1.1.0, still case 1."""
    old = node("x", "switch", "Switch", {"value": "{{ json.missing.deeper | int }}", "cases": "2", "case1": "a"},
               settings={"on_error": "continue"})
    flow = definition([node("m", "manualTrigger", "Start"), old], [edge("m", "x")])
    records = []
    walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(), on_step=records.append)
    switch = next(record for record in records if record.node_id == "x")
    assert {name: len(items) for name, items in switch.outputs.items()} == {"1": 1, "2": 0, "other": 0}
