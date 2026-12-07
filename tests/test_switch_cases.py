# SPDX-License-Identifier: AGPL-3.0-or-later
"""Switch with its own number of cases (plan 53; TODO of the editor): 1 to 10, four by default, so a workflow saved
before keeps its four; the outputs of the cases it does not use are not there (no edge, no data, not drawn)."""
from __future__ import annotations

from flowyard import definitions, nodes
from flowyard.engine import walk
from tests._engine import context, definition, edge, node

SWITCH = nodes.REGISTRY["switch"]


def _switch(**params):
    return node("x", "switch", "Switch", {"value": "{{ json.kind }}", **params})


def test_the_cases_it_uses_are_its_outputs():
    assert SWITCH.outputs_of({}) == ("1", "2", "3", "4", "other")  # a Switch saved before: four
    assert SWITCH.outputs_of({"cases": "2"}) == ("1", "2", "other")
    assert SWITCH.outputs_of({"cases": "10"}) == (*(str(n) for n in range(1, 11)), "other")
    assert SWITCH.outputs == SWITCH.outputs_of({"cases": "10"})  # every one it may have
    assert nodes.REGISTRY["if"].outputs_of({}) == nodes.REGISTRY["if"].outputs  # a step without cases: all of them
    described = next(one for one in nodes.describe() if one["type"] == "switch")
    assert described["counted_outputs"] == "cases"
    cases = next(param for param in described["params"] if param["name"] == "cases")
    assert cases["default"] == "4" and [choice["value"] for choice in cases["choices"]] == [str(n) for n in range(1, 11)]
    fifth = next(param for param in described["params"] if param["name"] == "case5")
    assert fifth["shown_when"] == {"cases": [str(n) for n in range(5, 11)]}


def test_an_edge_from_a_case_it_does_not_use_is_a_problem():
    flow = definition([node("m", "manualTrigger", "Start"), _switch(cases="6"), node("n", "noOp", "Next")],
                      [edge("m", "x"), {"from": "x", "output": "6", "to": "n", "input": "main"}])
    assert not [one for one in definitions.check(flow, full=True)[0] if one.node_id == "x"]
    flow["nodes"][1]["params"]["cases"] = "5"
    assert [one.message for one in definitions.check(flow, full=True)[0] if one.node_id == "x"] == \
        [definitions.UNKNOWN_OUTPUT]


def test_an_item_goes_to_one_of_its_cases_and_only_its_outputs_are_recorded():
    params = {"cases": "6", **{f"case{n}": f"k{n}" for n in range(1, 11)}}
    flow = definition([node("m", "manualTrigger", "Start"), _switch(**params)], [edge("m", "x")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"kind": k}} for k in ("k6", "k7", "k1")],
                       context=context(), on_step=records.append)
    switch = next(record for record in records if record.node_id == "x")
    assert outcome.status == "success"
    assert list(switch.outputs) == ["1", "2", "3", "4", "5", "6", "other"]
    assert [[item["json"]["kind"] for item in switch.outputs[name]] for name in ("1", "6", "other")] == \
        [["k1"], ["k6"], ["k7"]]  # case 7 is not used: its value is no case


def test_a_number_of_cases_that_is_none_counts_as_four():
    """Review of plans 51-54, I4: "²" is a digit to str.isdigit but no int (a 500 on Save); "٣" counted 3 here and
    4 in the editor; 0 or 11 cases are no choice."""
    for odd in ("²", "٣", "0", "11", "-1", " 3", 3, None, ""):
        assert SWITCH.outputs_of({"cases": odd}) == ("1", "2", "3", "4", "other"), odd
    flow = definition([node("m", "manualTrigger", "Start"), _switch(cases="²"), node("n", "noOp", "Next")],
                      [edge("m", "x"), {"from": "x", "output": "4", "to": "n", "input": "main"}])
    assert not [one for one in definitions.check(flow, full=True)[0] if one.node_id == "x" and one.field is None]


def test_a_run_refuses_a_pin_of_a_case_the_switch_does_not_use():
    """M10: as the definition refuses an edge from it."""
    from flowyard.projects import Invalid
    from flowyard.runs import service

    flow = definition([node("m", "manualTrigger", "Start"), _switch(cases="2")], [edge("m", "x")])
    assert service._pins(flow, {"x": {"2": [{"json": {}}]}})
    try:
        service._pins(flow, {"x": {"3": [{"json": {}}]}})
    except Invalid:
        pass
    else:
        raise AssertionError("a pin of case 3 of a Switch of two cases was taken")
