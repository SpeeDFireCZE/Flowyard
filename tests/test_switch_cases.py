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


def test_a_pin_keeps_only_the_outputs_the_step_has_now():
    """Review of plans 74-75, I2 (M10 of plan 53 refused it, so every run of the editor until Unpin): a pinned output
    the step has no more (a case removed, Other turned off, the error of a step that no longer keeps one) is left out;
    error stays while the step sends failed items to its error output."""
    from flowyard.runs import beside_pins

    item = [{"json": {}}]
    flow = definition([node("m", "manualTrigger", "Start"), _switch(_cases("1", "2"))], [edge("m", "x")])
    assert beside_pins.checked_pins(flow, {"x": {"2": item, "3": item, "other": item}})["x"]["outputs"] == {"2": item,
                                                                                                "other": item}
    flow["nodes"][1]["params"]["other"] = False
    assert beside_pins.checked_pins(flow, {"x": {"2": item, "other": item, "error": item}})["x"]["outputs"] == {"2": item}
    flow["nodes"][1]["settings"] = {"on_error": "error_output"}
    assert beside_pins.checked_pins(flow, {"x": {"2": item, "error": item}})["x"]["outputs"] == {"2": item, "error": item}


def test_a_failed_item_of_a_switch_with_continue_goes_to_its_first_case_as_before():  # review of plans 64-67, I1
    """On error Continue sends the item that failed to the step's first output: case 1 in 1.1.0, still case 1."""
    old = node("x", "switch", "Switch", {"value": "{{ json.missing.deeper | int }}", "cases": "2", "case1": "a"},
               settings={"on_error": "continue"})
    flow = definition([node("m", "manualTrigger", "Start"), old], [edge("m", "x")])
    records = []
    walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(), on_step=records.append)
    switch = next(record for record in records if record.node_id == "x")
    assert {name: len(items) for name, items in switch.outputs.items()} == {"1": 1, "2": 0, "other": 0}


def test_switch_says_on_the_canvas_its_cases_texts_unless_told_its_numbers():  # the owner, 9. 12. 2026
    from flowyard import definitions, nodes

    [labels] = [param for param in nodes.describe_one(nodes.REGISTRY["switch"])["params"] if param["name"] == "labels"]
    assert labels["kind"] == "choice" and labels["default"] == "value"
    assert [choice["value"] for choice in labels["choices"]] == ["value", "number"]
    flow = {"engine_version": 1, "settings": {}, "edges": [], "nodes": [
        {"id": "m", "name": "Start", "type": "manualTrigger", "position": [0, 0], "params": {}},
        {"id": "s", "name": "Kind", "type": "switch", "type_version": 2, "position": [200, 0],
         "params": {"value": "x", "cases": [{"id": "1", "value": "auto"}], "labels": "number"}}]}
    assert [problem for problem in definitions.check(flow, full=True)[0] if problem.node_id == "s"] == []
    flow["nodes"][1]["params"]["labels"] = "colour"
    assert [problem.field for problem in definitions.check(flow, full=True)[0] if problem.node_id == "s"] == ["labels"]


# Plan 74 (the owner, 9. 12. 2026): Other can be turned off; an item no case matches then goes nowhere.
def test_other_turned_off_is_no_output_and_an_unmatched_item_goes_nowhere():
    assert SWITCH.outputs_of({"cases": _cases("1", "2"), "other": False}) == ("1", "2")
    assert SWITCH.outputs_of({"cases": _cases("1"), "other": True}) == ("1", "other")
    assert SWITCH.outputs_of({"cases": _cases("1")}) == ("1", "other")  # on by default
    described = nodes.describe_one(SWITCH)
    assert described["optional_outputs"] == {"other": "other"}
    [other] = [param for param in described["params"] if param["name"] == "other"]
    assert (other["kind"], other["default"]) == ("switch", True)
    switch = _switch(_cases("2"))
    switch["params"]["other"] = False
    flow = definition([node("m", "manualTrigger", "Start"), switch], [edge("m", "x")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"kind": k}} for k in ("k2", "k9")],
                       context=context(), on_step=records.append)
    recorded = next(record for record in records if record.node_id == "x")
    assert outcome.status == "success" and {name: len(items) for name, items in recorded.outputs.items()} == {"2": 1}


def test_a_failed_item_of_a_switch_without_outputs_goes_nowhere():  # Review Focus 3
    switch = node("x", "switch", "Switch", {"value": "{{ json.missing.deeper | int }}", "cases": [], "other": False},
                  settings={"on_error": "continue"})
    switch["type_version"] = 2
    flow = definition([node("m", "manualTrigger", "Start"), switch], [edge("m", "x")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(), on_step=records.append)
    recorded = next(record for record in records if record.node_id == "x")
    assert outcome.status == "success" and recorded.outputs == {}


def test_a_connection_from_other_turned_off_is_refused():  # Review Focus 5
    switch = _switch(_cases("1"))
    flow = definition([node("m", "manualTrigger", "Start"), switch, node("n", "noOp", "Next")],
                      [edge("m", "x"), {"from": "x", "output": "other", "to": "n", "input": "main"}])
    assert not [one for one in definitions.check(flow, full=True)[0] if one.node_id == "x"]
    switch["params"]["other"] = False
    assert [one.message for one in definitions.check(flow, full=True)[0] if one.node_id == "x"] == \
        [definitions.UNKNOWN_OUTPUT]


# Plan 76 (the owner, 11. 12. 2026): a condition for each case; the first case whose condition holds takes the item.
def _conditioned(*cases, other=True):
    made = node("x", "switch", "Switch", {"value": "{{ json.kind }}", "other": other,
                                          "cases": [{"id": str(number), "operator": operator, "value": value}
                                                    for number, (operator, value) in enumerate(cases, 1)]})
    made["type_version"] = 3
    return made


def _routed(switch, kinds):
    flow = definition([node("m", "manualTrigger", "Start"), switch], [edge("m", "x")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"kind": kind}} for kind in kinds],
                       context=context(), on_step=records.append)
    recorded = next(record for record in records if record.node_id == "x")
    assert outcome.status == "success"
    return {name: [one["json"]["kind"] for one in items] for name, items in recorded.outputs.items() if items}


def test_each_case_by_its_condition_the_first_that_holds():
    switch = _conditioned(("not_contains", "car"), ("starts_with", "car"), ("is_empty", ""), ("equals", ""))
    assert _routed(switch, ["bike", "carpet", "", "car"]) == {"1": ["bike", ""], "2": ["carpet", "car"]}
    assert _routed(_conditioned(("is_empty", ""), ("equals", "")), ["", "x"]) == {"1": [""], "other": ["x"]}


def test_a_switch_of_version_2_runs_its_cases_as_equals():
    assert _routed(_switch(_cases("1", "2")), ["k2", "k1", "k9"]) == {"1": ["k1"], "2": ["k2"], "other": ["k9"]}
