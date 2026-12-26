# SPDX-License-Identifier: AGPL-3.0-or-later
"""The checks of a workflow's definition (design 0.1, 6.4; design of the editor, E4): the structure
always (known steps, unique ids and names, connections between existing steps and their outputs,
no cycle); a full check for production also wants a trigger and every required value."""
from __future__ import annotations

import copy

import pytest

from flowyard import definitions
from tests._engine import definition


def node(node_id, kind, name, params=None, x=0):
    return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, 0],
            "params": params or {}, "credentials": {}, "settings": {}}


def edge(source, target, output="main"):
    return {"from": source, "output": output, "to": target, "input": "main"}


GOOD = {"engine_version": 1, "settings": {},
        "nodes": [node("a", "manualTrigger", "Manual trigger"),
                  node("b", "httpRequest", "HTTP Request", {"url": "https://example.com"}, 240),
                  node("c", "if", "IF", {"conditions": [{"left": "{{ $json.ok }}", "operator": "equals", "right": "1"}]},
                       480)],
        "edges": [edge("a", "b"), edge("b", "c")]}


def _key(pair):
    return (pair[0] or "", pair[1])


def messages(found):
    return sorted(((problem.node_id, problem.message) for problem in found), key=_key)


def test_a_good_definition_has_no_problem():
    assert definitions.check(GOOD, full=True) == ([], [])


def test_the_structure_is_checked_always():
    broken = copy.deepcopy(GOOD)
    broken["nodes"].append(node("d", "nonsense", "Odd"))
    broken["nodes"].append(node("b", "set", "Again"))  # a second id b
    broken["nodes"].append(node("e", "set", "IF"))  # a second name IF
    broken["edges"] += [edge("c", "x"), edge("c", "a", output="maybe"), edge("c", "b", output="true")]  # missing, bad output, cycle
    for full in (False, True):
        errors, _warnings = definitions.check(broken, full=full)
        found = {problem.message for problem in errors}
        assert {definitions.UNKNOWN_STEP, definitions.DUPLICATE_ID, definitions.DUPLICATE_NAME,
                definitions.EDGE_TO_NOTHING, definitions.UNKNOWN_OUTPUT, definitions.CYCLE} <= found, full


def test_production_wants_a_trigger_and_the_required_values():
    incomplete = copy.deepcopy(GOOD)
    incomplete["nodes"] = [node("b", "httpRequest", "HTTP Request")]
    incomplete["edges"] = []
    errors, warnings = definitions.check(incomplete, full=True)
    assert messages(errors) == sorted([(None, definitions.NO_TRIGGER), ("b", definitions.REQUIRED)], key=_key)
    assert warnings == []
    errors, warnings = definitions.check(incomplete, full=False)
    assert errors == [] and messages(warnings) == sorted([(None, definitions.NO_TRIGGER), ("b", definitions.REQUIRED)],
                                                         key=_key)


def test_a_required_value_names_its_field():
    errors, _ = definitions.check({"engine_version": 1, "settings": {}, "edges": [],
                                   "nodes": [node("w", "webhookTrigger", "Webhook", {"path": "  "})]}, full=True)
    assert [(problem.node_id, problem.field) for problem in errors] == [("w", "path")]


def test_something_that_is_no_definition_is_refused():
    for wrong in (None, [], {"nodes": "x"}, {"nodes": [], "edges": [1]}, {"nodes": [{"id": 3}], "edges": []},
                  one({**node("b", "smb", "NAS"), "credentials": "x"}), one({**node("b", "smb", "NAS"), "credentials": [1]})):
        errors, _ = definitions.check(wrong, full=False)
        assert [problem.message for problem in errors] == [definitions.NOT_A_DEFINITION], wrong


# --- shapes the editor could not open again (review of plan 09, I5, M6) -------------------------------

def one(node_):
    return {"engine_version": 1, "settings": {}, "edges": [], "nodes": [node_]}


def refused(definition, full=False):
    errors, _ = definitions.check(definition, full=full)
    return sorted((problem.field, problem.message) for problem in errors)


@pytest.mark.parametrize(("change", "field", "message"), [
    ({"position": None}, None, "BAD_POSITION"), ({"position": [1]}, None, "BAD_POSITION"),
    ({"position": ["x", 2]}, None, "BAD_POSITION"), ({"type_version": 99}, None, "UNKNOWN_VERSION"),
    ({"name": "x" * 101}, "name", "BAD_NAME"), ({"name": "  "}, "name", "BAD_NAME"), ({"id": "y" * 65}, None, "BAD_ID"),
    ({"params": {"url": "https://a", "nonsense": 1}}, "nonsense", "UNKNOWN_PARAM"),
    ({"params": {"url": 5}}, "url", "BAD_VALUE"), ({"params": {"url": "a", "timeout_seconds": "30"}}, "timeout_seconds", "BAD_VALUE"),
    ({"params": {"url": "a", "method": "BREW"}}, "method", "BAD_VALUE"),
    ({"params": {"url": "a", "headers": [{"name": "a"}]}}, "headers", "BAD_VALUE"),
    ({"params": {"url": "a", "headers": "x"}}, "headers", "BAD_VALUE"),
    # How a step handles a failed item (design of runs, B2): on_error and retry, within their ranges.
    ({"settings": {"on_error": "ignore"}}, "on_error", "BAD_VALUE"),
    ({"settings": {"retry": {"max": 6, "wait_seconds": 5}}}, "retry", "BAD_VALUE"),
    ({"settings": {"retry": {"max": 2, "wait_seconds": 0}}}, "retry", "BAD_VALUE"),
    ({"settings": {"retry": {"max": True, "wait_seconds": 5}}}, "retry", "BAD_VALUE"),
    ({"settings": {"retry": "often"}}, "retry", "BAD_VALUE"),
    ({"settings": {"disabled": "yes"}}, "disabled", "BAD_VALUE"),
    ({"settings": "x"}, None, "BAD_SETTINGS"),
])
def test_a_step_of_a_wrong_shape_is_refused(change, field, message):
    step = {**node("b", "httpRequest", "HTTP Request", {"url": "https://example.com"}), **change}
    assert refused(one(step)) == [(field, getattr(definitions, message))]


def test_the_settings_of_how_a_step_handles_a_failure_are_kept():
    step = {**node("b", "httpRequest", "HTTP Request", {"url": "https://example.com"}),
            "settings": {"on_error": "continue", "retry": {"max": 5, "wait_seconds": 60}, "disabled": True}}
    assert refused(one(step)) == []


def nested(levels):
    value = 1
    for _ in range(levels):
        value = {"a": value}
    return value


def test_json_too_deep_is_refused():
    """A JSON setting deeper than 20 levels does not fit; a definition deeper than 40 is none (its
    reads failed with 300 levels)."""
    step = node("b", "httpRequest", "HTTP Request", {"url": "https://example.com", "body": nested(25)})
    assert refused(one(step)) == [("body", definitions.BAD_VALUE)]
    step["params"]["body"] = nested(300)
    assert refused(one(step)) == [(None, definitions.NOT_A_DEFINITION)]


@pytest.mark.parametrize("version", [1, None])
def test_a_definition_nested_past_every_reading_is_refused_too(version):
    """A step of an older version was converted first: a RecursionError, a page 500."""
    step = node("s", "summarize", "Sum", {"group_by": nested(5000)})
    assert refused(one({**step, "type_version": version} if version else step)) == [(None, definitions.NOT_A_DEFINITION)]


def test_a_webhook_path_is_text_of_allowed_characters():
    for path, message in ((7, "BAD_VALUE"), ("orders new", "BAD_PATH"), ("a" * 201, "BAD_PATH")):
        step = node("w", "webhookTrigger", "Webhook", {"path": path, "method": "POST", "respond": "immediately"})
        assert refused(one(step)) == [("path", getattr(definitions, message))], path
    good = node("w", "webhookTrigger", "Webhook", {"path": "/orders/new-1.json", "method": "POST", "respond": "immediately"})
    assert refused(one(good)) == []


def test_names_differ_as_the_editor_folds_them_and_a_circle_names_a_step():
    pair = {"engine_version": 1, "settings": {}, "edges": [],
            "nodes": [node("a", "set", "Straße", {"fields": [{"name": "x", "value": "1"}]}),
                      node("b", "set", "STRASSE", {"fields": [{"name": "x", "value": "1"}]})]}
    assert refused(pair) == []  # lower case, as the editor's toLowerCase
    circle = {"engine_version": 1, "settings": {}, "nodes": [node("a", "set", "A"), node("b", "set", "B")],
              "edges": [edge("a", "b"), edge("b", "a")]}
    errors, _ = definitions.check(circle, full=False)
    assert [(problem.node_id, problem.message) for problem in errors if problem.message == definitions.CYCLE] in \
        ([("a", definitions.CYCLE)], [("b", definitions.CYCLE)])


# --- a connection turned off (design of the editor, E7) -----------------------------------------------

def two_with(connection):
    return {"engine_version": 1, "settings": {}, "edges": [connection],
            "nodes": [node("a", "manualTrigger", "Go"), node("b", "set", "Set", {"fields": [{"name": "x", "value": "1"}]}, 300)]}


def test_a_connection_may_be_turned_off():
    for state in (True, False):
        errors, _ = definitions.check(two_with({**edge("a", "b"), "disabled": state}), full=True)
        assert errors == [], state


def test_disabled_is_true_or_false():
    for state in ("yes", 1, None):
        assert refused(two_with({**edge("a", "b"), "disabled": state})) == [(None, definitions.NOT_A_DEFINITION)], state


def test_a_circle_through_a_turned_off_connection_is_a_circle():
    circle = {"engine_version": 1, "settings": {}, "nodes": [node("a", "set", "A"), node("b", "set", "B")],
              "edges": [edge("a", "b"), {**edge("b", "a"), "disabled": True}]}
    errors, _ = definitions.check(circle, full=False)
    assert definitions.CYCLE in [problem.message for problem in errors]


def test_the_same_connection_twice_is_refused():
    """Declined by the review of plan 10 as older than it: two connections of one key could differ in
    their state, and the editor would switch only the first."""
    twice = two_with(edge("a", "b"))
    twice["edges"].append({**edge("a", "b"), "disabled": True})
    assert refused(twice) == [(None, definitions.DUPLICATE_CONNECTION)]


# -- plan 20, Task 2: the ways back of a loop ---------------------------------------------------------------
def into(source, target, target_input, output="main"):
    return {"from": source, "output": output, "to": target, "input": target_input}


def looped(*more_nodes, edges):
    return {"engine_version": 1, "settings": {},
            "nodes": [node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": 2}, 240),
                      node("a", "set", "Each", {"fields": [{"name": "x", "value": "1"}]}, 480),
                      node("d", "noOp", "After", None, 720), *more_nodes],
            "edges": [edge("m", "l"), edge("l", "a", "batch"), edge("l", "d", "done"), *edges]}


def test_a_way_back_into_a_loop_may_close_a_circle():
    assert definitions.check(looped(edges=[into("a", "l", "back")]), full=True) == ([], [])
    nested = looped(node("k", "loop", "Inner", {"batch_size": 1}, 600), node("b", "noOp", "Inner each", None, 700),
                    edges=[edge("a", "k"), edge("k", "b", "batch"), into("b", "k", "back"), into("k", "l", "back", "done")])
    assert definitions.check(nested, full=True) == ([], [])


def test_any_other_circle_is_refused():
    errors, _ = definitions.check(looped(edges=[into("a", "l", "back"), into("a", "l", "main")]), full=False)
    assert ("l", "The connections go round in a circle.") in messages(errors) or \
        ("a", "The connections go round in a circle.") in messages(errors)


def test_the_way_back_comes_from_the_loop_s_batch():
    errors, _ = definitions.check(looped(edges=[into("d", "l", "back")]), full=False)
    assert messages(errors) == [("l", "The way back into a loop comes from the steps of its batch.")]
    errors, _ = definitions.check(looped(edges=[into("l", "l", "back", "batch")]), full=False)
    assert messages(errors) == [("l", "The way back into a loop comes from the steps of its batch.")]


def test_a_step_of_a_batch_takes_nothing_from_outside_it():
    errors, _ = definitions.check(looped(edges=[into("a", "l", "back"), edge("m", "a")]), full=False)
    assert messages(errors) == [("a", "A step of a loop's batch takes connections only from the batch's steps.")]
    errors, _ = definitions.check(looped(edges=[into("a", "l", "back"), edge("l", "a", "done")]), full=False)
    assert ("a", "A step of a loop's batch takes connections only from the batch's steps.") in messages(errors)


def test_a_way_back_never_skips_a_loop_inside():
    """Review of plan 20, I2: a step inside the inner loop's batch led back into the outer loop; the
    outer one then gathered only the inner loop's last batch."""
    skipping = looped(node("k", "loop", "Inner", {"batch_size": 1}, 600), node("b", "noOp", "Inner each", None, 700),
                      edges=[edge("a", "k"), edge("k", "b", "batch"), into("b", "k", "back"), into("b", "l", "back")])
    errors, _ = definitions.check(skipping, full=False)
    assert messages(errors) == [("l", "The way back into a loop comes from the steps of its batch.")]


# A step turned off (the owner, 4. 12.; review of the change).

def _off(step):
    return {**step, "settings": {"disabled": True}}


def test_a_trigger_cannot_be_turned_off():
    """It would only look off: schedules, webhooks and forms start runs by themselves (review C1)."""
    flow = definition([_off(node("m", "manualTrigger", "Start")), node("s", "set", "Set", {}, 200)], [edge("m", "s")])
    errors, _warnings = definitions.check(flow, full=False)
    assert [(problem.node_id, problem.field) for problem in errors] == [("m", "disabled")]


def test_a_step_turned_off_needs_none_of_its_values_and_answers_nothing():
    """Review M7: an unfinished step turned off does not stop Save to production; a turned-off Respond to webhook is
    no answer."""
    flow = definition([node("m", "manualTrigger", "Start"), _off(node("h", "httpRequest", "Call", {"url": ""}, 200))],
                      [edge("m", "h")])
    assert definitions.check(flow, full=True)[0] == []
    hook = definition([node("w", "webhookTrigger", "Hook", {"path": "x", "respond": "respond_step"}),
                       _off(node("r", "respondToWebhook", "Answer", {}, 200))], [edge("w", "r")])
    assert "respond" in [problem.field for problem in definitions.check(hook, full=True)[0]]
