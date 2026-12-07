# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps Run a workflow and When a workflow calls (spec 2026-11-29-flowyard-flow-control-design.md;
plan 20, Task 4), with the run's call of a workflow made up here (the worker's is Task 5)."""
from __future__ import annotations

import copy

from flowyard import definitions, nodes
from flowyard.engine import StepFailed, walk
from tests._engine import context, definition, edge, node


def numbers(*values):
    return [{"json": {"n": value}} for value in values]


def run_one(params, items, call):
    flow = definition([node("m", "manualTrigger", "Start"), node("r", "runWorkflow", "Run", params, 200)], [edge("m", "r")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=items, context=context(call_workflow=call),
                       on_step=records.append)
    return outcome, [record for record in records if record.node_id == "r"]


def test_all_items_go_in_one_run_and_the_step_gives_its_result():
    calls = []

    def call(workflow_id, items, wait):
        calls.append((workflow_id, [one["json"] for one in items], wait))
        return [{"json": {"sum": sum(one["json"]["n"] for one in items)}}]

    outcome, (record,) = run_one({"workflow": 7, "send": "all", "wait": True}, numbers(1, 2), call)
    assert outcome.status == "success" and calls == [(7, [{"n": 1}, {"n": 2}], True)]
    assert record.outputs["main"] == [{"json": {"sum": 3}}]


def test_each_item_in_a_run_of_its_own():
    calls = []

    def call(workflow_id, items, wait):
        calls.append([one["json"]["n"] for one in items])
        return [{"json": {"twice": items[0]["json"]["n"] * 2}}]

    _outcome, (record,) = run_one({"workflow": 7, "send": "each", "wait": True}, numbers(1, 2, 3), call)
    assert calls == [[1], [2], [3]] and [one["json"]["twice"] for one in record.outputs["main"]] == [2, 4, 6]


def test_without_waiting_the_step_passes_its_own_items_on():
    _outcome, (record,) = run_one({"workflow": 7, "send": "all", "wait": False}, numbers(5), lambda *_: [])
    assert record.outputs["main"] == numbers(5)


def test_a_refusal_of_the_call_fails_the_step():
    def call(workflow_id, items, wait):
        raise StepFailed("The workflow “{name}” failed: {error}", name="Sum", error="no")

    outcome, (record,) = run_one({"workflow": 7, "send": "all", "wait": True}, numbers(1), call)
    assert (outcome.status, outcome.error_message, record.status) == ("error", "The workflow “{name}” failed: {error}", "error")


def test_without_a_run_s_call_the_step_says_so():
    outcome, _ = run_one({"workflow": 7}, numbers(1), None)
    assert outcome.error_message == "Run a sub-workflow runs only in a run on the server."  # renamed 3. 12.


def test_when_a_workflow_calls_gives_what_was_sent_and_one_empty_item_by_hand():
    step = nodes.REGISTRY["calledByWorkflow"]
    assert step.is_trigger() and step.sample_items({"params": {}}) == [{"json": {}}]
    records = []
    flow = definition([node("c", "calledByWorkflow", "Called", {"callers": "project"})], [])
    walk.run(flow, start_node_id="c", first_items=numbers(4), context=context(), on_step=records.append)
    assert records[0].outputs["main"] == numbers(4)


GOOD = definition([node("c", "calledByWorkflow", "Called", {"callers": "project"}),
                   node("r", "runWorkflow", "Run", {"workflow": 3, "send": "all", "wait": True}, 200)], [edge("c", "r")])


def test_the_check_takes_one_call_trigger_and_a_workflow_by_its_id():
    assert definitions.check(GOOD, full=True) == ([], [])
    two = copy.deepcopy(GOOD)
    two["nodes"].append(node("d", "calledByWorkflow", "Called too", {"callers": "any"}, 0, 200))
    errors, _ = definitions.check(two, full=False)
    assert [(problem.node_id, problem.message) for problem in errors] == [("d", "A workflow has one step When a workflow calls.")]
    for bad in ("3", True, 0, -1, 2**63):
        wrong = copy.deepcopy(GOOD)
        wrong["nodes"][1]["params"]["workflow"] = bad
        errors, _ = definitions.check(wrong, full=False)
        assert [(problem.node_id, problem.field) for problem in errors] == [("r", "workflow")], bad
    missing = copy.deepcopy(GOOD)
    del missing["nodes"][1]["params"]["workflow"]
    errors, _ = definitions.check(missing, full=True)
    assert [(problem.node_id, problem.field, problem.message) for problem in errors] == [("r", "workflow", "Fill this in.")]


def test_each_item_is_retried_and_handled_on_its_own():
    """Review of plan 20, I4: a retry ran the items that had passed again (twice their side effects)."""
    calls, failed = [], set()

    def call(workflow_id, items, wait):
        number = items[0]["json"]["n"]
        calls.append(number)
        if number == 2 and number not in failed:
            failed.add(number)
            raise StepFailed("The workflow “{name}” failed (its run {run}).", name="Sum", run=9)
        return [{"json": {"done": number}}]

    flow = definition([node("m", "manualTrigger", "Start"),
                       node("r", "runWorkflow", "Run", {"workflow": 7, "send": "each", "wait": True}, 200,
                            settings={"retry": {"max": 1, "wait_seconds": 1}})], [edge("m", "r")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=numbers(1, 2, 3), context=context(call_workflow=call),
                       on_step=records.append)
    assert outcome.status == "success" and calls == [1, 2, 2, 3]
    flow["nodes"][1]["settings"] = {"on_error": "continue"}
    calls.clear()
    failed.clear()
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=numbers(1, 2), context=context(call_workflow=call),
                       on_step=records.append)
    assert outcome.status == "success" and [one["json"] for one in records[-1].outputs["main"]] == [{"done": 1}, {"n": 2}]
    described = {step["type"]: step for step in nodes.describe()}["runWorkflow"]
    assert described["batch"] is True and described["by_item_when"] == {"param": "send", "value": "each"}


def test_the_step_is_called_run_a_sub_workflow():
    """The owner, 30. 11.: Run a workflow is called Run a sub-workflow (Spustit subworkflow); its type stays."""
    from flowyard import i18n, nodes

    step = nodes.REGISTRY["runWorkflow"]
    assert step.label == "Run a sub-workflow" and i18n.translate(step.label, "cs") == "Spustit subworkflow"
