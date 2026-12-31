# SPDX-License-Identifier: AGPL-3.0-or-later
"""A number of a step's settings that an expression gives (the owner, 30. 12. 2026: a value of an earlier step into Wait, Limit and time
limits too; plan 96)."""
from __future__ import annotations

import math
import time

import pytest

from flowyard import definitions, i18n, nodes
from flowyard.engine import StepFailed, walk
from flowyard.engine.explained import EMPTY, NOT_A_NUMBER
from flowyard.nodes import code as code_step
from flowyard.nodes.base import EXPRESSION_EXPLAINED, StepContext
from flowyard.nodes.services import jira
from flowyard.runs.records import kept_error
from tests._engine import context, definition, edge, node

NUMBERS = [(step, param) for step in nodes.REGISTRY.values() for param in step.params if param["kind"] == "number"]
WORKED_OUT = [(step, param) for step, param in NUMBERS if not step.is_trigger()]
GIVEN = "{{ json.n }}"
ASKED_WITH = {"valid_for": {"validity": True}, "remind_after": {"reminder": True}}  # the switch such a number is behind


def _made(step, params):
    return {**node("s", step.type, "Step", params, 200), "type_version": step.type_version}


def _flow(step, params):
    return definition([node("m", "manualTrigger", "Start"), _made(step, params)], [edge("m", "s")])


def _problems(step, name, value):
    return [problem.message for problem in definitions.of_step(_made(step, {name: value})) if problem.field == name]


def _worked_out(step, name, item, value=GIVEN):
    return StepContext(node=_made(step, {name: value}), step=step, items=[{"json": item}], run=context(), steps={}).param(name)


def _records(flow, items, **overrides):
    records = []
    walk.run(flow, start_node_id="m", first_items=[{"json": item} for item in items], context=context(**overrides), on_step=records.append)
    return records


def _run(type, params, items, **overrides):
    """What the step gave, and its error."""
    record = _records(_flow(nodes.REGISTRY[type], params), items, **overrides)[-1]
    return record.outputs, record.error


def test_every_number_of_a_step_that_gets_items_takes_an_expression():
    """Also where saving, and going to production, check the number itself (Code's time, how long an Approval is valid): it is not known yet."""
    assert len(WORKED_OUT) > 12
    assert {"wait", "limit", "loop", "httpRequest", "approval", "code"} <= {step.type for step, _param in WORKED_OUT}
    for step, param in WORKED_OUT:
        name = param["name"]
        for value in (GIVEN, f"  {GIVEN}\n"):
            flow = _flow(step, {**ASKED_WITH.get(name, {}), name: value})
            assert [problem for problem in definitions.check(flow, full=True)[0] if problem.field == name] == [], (step.type, name, value)


def test_a_start_step_s_number_stays_one_as_it_is_read_before_there_is_an_item():
    fixed = [(step, param) for step, param in NUMBERS if step.is_trigger()]
    assert {step.type for step, _param in fixed} >= {"scheduleTrigger", "emailTrigger"}
    for step, param in fixed:
        assert _problems(step, param["name"], GIVEN), (step.type, param["name"])


def test_the_editor_is_told_which_numbers_take_an_expression_and_which_may_be_below_zero():
    told = {(step["type"], param["name"]): param for step in nodes.describe() if step["type"] in nodes.BUILT_IN for param in step["params"]}
    assert {place for place, param in told.items() if param.get("expression")} == {(step.type, param["name"]) for step, param in WORKED_OUT}
    assert [place for place, param in told.items() if param.get("signed")] == [("dateTime", "amount")]  # a phone's keys have no minus


def test_a_range_is_said_to_the_editor_in_the_reader_s_language():
    with i18n.language("cs"):
        told = {(step["type"], param["name"]): param for step in nodes.describe() for param in step["params"] if "range" in param}
    assert told["wait", "seconds"]["range"] == [0, 300, "Počkat jde 0 až 300 sekund."]
    assert {place: (*param["range"][:2], param.get("whole", False)) for place, param in told.items()} == {
        ("wait", "seconds"): (0, 300, False), ("loop", "batch_size"): (1, 10_000, True), ("limit", "count"): (1, 100_000, True),
        ("respondToWebhook", "code"): (200, 599, True), ("code", "time_limit"): (1, 60, False),
        **{(step, name): (1, 720, True) for step in ("approval", "formWait") for name in ("valid_for", "remind_after")}}  # hours
    assert told["approval", "valid_for"]["unit"] == {"param": "valid_unit", "of": {"hours": 1, "days": 24}}


@pytest.mark.parametrize("value", ["5", f"5{GIVEN}", f"{GIVEN} s", "", "{{", "{{ json.n", "}} {{", "{{}", "{{}}", "{{ }}", f"{GIVEN}{GIVEN}", f"{GIVEN} {GIVEN}", f"{GIVEN} }}}}", True, [GIVEN], {"a": GIVEN}])
def test_anything_beside_a_number_or_one_expression_is_refused(value):
    assert _problems(nodes.REGISTRY["wait"], "seconds", value) == [definitions.BAD_VALUE]


def test_the_braces_of_an_expression_in_a_text_or_a_mapping_of_it_begin_no_other_one():
    for value in ('{{ json.t | replace("{{", "") | number }}', '{{ {"a": {"b": 7}}.a.b }}', "{{ '}}' | length }}", "{{ (json.a }}"):  # the last one a run refuses, and says why
        assert _problems(nodes.REGISTRY["wait"], "seconds", value) == [], value


def test_a_step_gets_a_number_whatever_it_asks():
    for step, param in WORKED_OUT:
        name, number = param["name"], max(7, param.get("range", [7])[0])  # the code of an answer is 200 and more
        for written in (number, str(number), f" {number} ", float(number)):
            got = _worked_out(step, name, {"n": written})
            assert (got, type(got)) == (number, int), (step.type, name, written)
        assert _worked_out(step, name, {"n": number}, "{{ json.n * 2 }}") == 2 * number
        assert _worked_out(step, name, {}, f"{{{{ json.n | default({number}) }}}}") == number


def test_a_number_a_step_does_not_take_is_said_in_its_words_written_there_or_worked_out():
    for step, param in WORKED_OUT:
        low, high, why = param.get("range", (-math.inf, math.inf, None))
        for number in (2.5, -3, 0, 10**6):
            is_taken = low <= number <= high and not ("range" in param and param.get("whole") and number % 1)
            asked = [(number, {})]
            if "within" not in param:  # there the one worked out is the nearest
                asked.append((GIVEN, {"n": str(number)}))
            for value, item in asked:
                try:
                    found = _worked_out(step, param["name"], item, value)
                except StepFailed as failed:
                    found = failed.message
                assert found == (number if is_taken else why), (step.type, param["name"], value)


def test_a_count_of_2_0_is_2_and_an_emptied_one_is_said_where_the_step_needs_it():
    limit = nodes.REGISTRY["limit"]
    count = _worked_out(limit, "count", {}, 2.0)  # as the JSON of an API's client may have it; no list is cut at 2.0
    assert (count, type(count)) == (2, int)
    with pytest.raises(StepFailed) as failed:
        _worked_out(limit, "count", {}, None)
    assert failed.value.message == limit.param_named("count")["range"][2]
    assert _worked_out(nodes.REGISTRY["code"], "time_limit", {}, None) is None  # its usual time


@pytest.mark.parametrize("item,why,said", [
    ({"n": "soon"}, NOT_A_NUMBER, "soon"), ({"n": True}, NOT_A_NUMBER, "true"), ({"n": "1_0"}, NOT_A_NUMBER, "1_0"),
    ({"n": "nan"}, NOT_A_NUMBER, "nan"), ({"n": "12,50"}, NOT_A_NUMBER, "12,50"), ({"n": [1]}, NOT_A_NUMBER, "[1]"),
    ({"n": None}, EMPTY, None), ({}, EMPTY, None),
    ({"n": "9" * 5000}, NOT_A_NUMBER, "…")])  # int() refuses more than 4300 digits, and what it raised nobody caught
def test_what_is_no_number_is_said_with_the_name_of_the_setting(item, why, said):
    for step, param in WORKED_OUT:
        with pytest.raises(StepFailed) as failed:
            _worked_out(step, param["name"], item)
        assert failed.value.message == EXPRESSION_EXPLAINED
        assert {"value": None, **failed.value.values} == \
            {"name_label": param["label"], "source": f"'{GIVEN}'", "why_said": why, "value": said}, (step.type, param["name"])


def test_wait_limit_and_loop_take_the_number_of_the_first_item():
    slept = []
    outputs, _error = _run("wait", {"seconds": GIVEN}, [{"n": "3"}, {"n": 200}], sleep=slept.append)
    assert len(outputs["main"]) == 2 and sum(slept) == 3
    outputs, _error = _run("limit", {"count": GIVEN}, [{"n": 2}, {"n": 1}, {"n": 9}])
    assert [one["json"]["n"] for one in outputs["main"]] == [2, 1]
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": GIVEN}, 200),
                       node("b", "noOp", "Body", {}, 400)], [edge("m", "l"), edge("l", "b", "batch"), {**edge("b", "l"), "input": "back"}])
    assert next(record.times for record in _records(flow, [{"n": 2}] * 5) if record.node_id == "b") == 3  # batches of 2, 2 and 1


def test_the_code_step_s_time_is_worked_out_for_each_item():
    step, items = nodes.REGISTRY["code"], [{"json": {"n": 2}}, {"json": {"n": "3"}}]
    ctx = StepContext(node=_made(step, {"time_limit": GIVEN}), step=step, items=items, run=context(), steps={})
    assert [code_step._seconds(ctx, index) for index in (0, 1)] == [2, 3]


def test_a_secret_is_not_told_by_a_number_that_is_none():
    """What an expression gave stands in the step's error: a secret there is masked as in every other."""
    with pytest.raises(StepFailed) as failed:
        _worked_out(nodes.REGISTRY["wait"], "seconds", {"n": "s3cr3t-of-the-vault"})
    said = {"message": failed.value.message, "values": failed.value.values, "item": 0, "attempt": 1}
    assert "s3cr3t" in str(said) and "s3cr3t" not in str(kept_error(said, ["s3cr3t-of-the-vault"]))


@pytest.mark.parametrize("type,params", [
    ("wait", {"seconds": GIVEN}), ("limit", {"count": GIVEN}), ("loop", {"batch_size": GIVEN}), ("respondToWebhook", {"code": GIVEN}),
    ("httpRequest", {"url": "https://example.com/", "timeout_seconds": GIVEN})])
def test_a_step_that_gets_no_number_fails_as_any_other(type, params):
    """Loop is walked by the engine itself: its number is read where nobody caught what went wrong."""
    error = _run(type, params, [{"n": "soon"}], respond=lambda _answer: None)[1]
    assert (error["message"], error["values"]["value"]) == (EXPRESSION_EXPLAINED, "soon")


@pytest.mark.parametrize("written,taken", [(90, 60), (0, 1), (-5, 1), (0.5, 1), (2, 2), (None, 5)])
def test_a_time_written_for_code_that_is_none_is_the_nearest_as_before(written, taken):
    """UAT and the editor run such a step, and say so beside it; production never took it."""
    step = nodes.REGISTRY["code"]
    ctx = StepContext(node=_made(step, {"time_limit": written}), step=step, items=[{"json": {}}], run=context(deadline=time.monotonic() + 600), steps={})
    assert code_step._seconds(ctx, 0) == taken


def test_a_step_that_takes_the_nearest_number_shows_which_that_is():
    """"Result: 400" stood under a time limit of which the call got 300 (review of plan 96)."""
    nearest = {(step.type, param["name"]): param["within"] for step, param in WORKED_OUT if "within" in param}
    assert {("httpRequest", "timeout_seconds"), ("jira", "timeout_seconds"), ("ai", "max_tokens"), ("crypto", "length"), ("postgres", "timeout_seconds")} <= nearest.keys()
    assert all("range" in param or "within" in param for step, param in WORKED_OUT if (step.type, param["name"]) != ("dateTime", "amount"))
    for (kind, name), (low, high) in nearest.items():
        step = nodes.REGISTRY[kind]
        assert (_worked_out(step, name, {"n": low - 5}), _worked_out(step, name, {"n": high + 5}), _worked_out(step, name, {"n": low + 1})) == (low, high, low + 1)
        assert _worked_out(step, name, {}, high + 5) == high + 5  # one written there the step takes as before
    assert _worked_out(nodes.REGISTRY["crypto"], "length", {"n": 7.9}) == 7


def test_a_number_nobody_sees_is_not_worked_out():
    """Jira's most behind All the issues it finds: the step failed for a setting its window did not show."""
    asked = []

    class Api:
        cloud = True

        def search(self, _jql, _fields, limit):
            asked.append(limit)
            return []

    step = nodes.REGISTRY["jira"]
    for params in ({"return_all": True, "limit": "{{ json.none }}"}, {"return_all": False, "limit": GIVEN}, {"return_all": False, "limit": 0}):
        ctx = StepContext(node=_made(step, params), step=step, items=[{"json": {"n": 7}}], run=context(), steps={})
        jira._issue(Api(), "search", jira._Params(ctx, 0), {}, ctx)
    assert asked == [None, 7, 50]
