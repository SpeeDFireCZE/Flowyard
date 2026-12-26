# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workflows as somebody wrote them (audit of 24. 12. 2026): the largest is checked in time with its size, an odd one is
said and never breaks a page, and what is kept can be shown again."""
from __future__ import annotations

import json

import pytest

from flowyard import definitions, nodes, step_versions, strict_json
from flowyard.engine import StepFailed, loops, walk
from flowyard.engine.expressions import default_engine
from flowyard.logship import targets
from flowyard.nodes.services import form_wait
from flowyard.secrets import base as vaults
from tests._engine import context, definition, edge, node
from tests._world import API, build, sign_in


@pytest.mark.parametrize(("one", "other", "same"), [
    ({"a": [30]}, {"a": [30.0]}, True), (1, True, False), ([0], [False], False), ({"a": 1}, {"a": 1, "b": None}, False),
    ({"a": None}, {"b": None}, False), (90071992547409931, 90071992547409931.0, False), ("1", 1, False), ([1, 2], [2, 1], False),
    ({"b": 1, "a": {"c": True}}, {"a": {"c": True}, "b": 1}, True), (None, None, True), ([], {}, False)])
def test_when_two_values_are_the_same_json(one, other, same):
    assert strict_json.same_after_a_browser(one, other) is same and strict_json.same_after_a_browser(other, one) is same
    assert strict_json.same(one, other) is (same and "30.0" not in str(other))  # but for a variable 1.0 typed over 1


class Edge(dict):
    """A connection that counts how often it is looked at: what a check costs, on any machine."""

    looks = 0

    def __getitem__(self, key):
        Edge.looks += 1
        return super().__getitem__(key)


def _counted(nodes, edges):
    Edge.looks = 0
    return definition(nodes, [Edge(one) for one in edges])


def test_loops_one_in_another_are_checked_in_time_with_their_number():
    many = 60
    nodes = [node("m", "manualTrigger", "Start"), *(node(f"l{index}", "loop", f"Loop {index}") for index in range(many))]
    edges = [edge("m", "l0"), *(edge(f"l{index}", f"l{index + 1}", "batch") for index in range(many - 1))]
    errors, _warnings = definitions.check(_counted(nodes, edges), full=False)
    assert errors == [] and Edge.looks < 30 * many * many  # five hundred of them kept the server busy for minutes


def test_webhooks_that_wait_for_an_answer_are_checked_in_time_with_their_number():
    many = 60
    nodes = [*(node(f"w{index}", "webhookTrigger", f"Webhook {index}", {"path": f"p{index}", "respond": "respond_step"})
               for index in range(many)), *(node(f"s{index}", "set", f"Set {index}") for index in range(many))]
    edges = [*(edge(f"w{index}", "s0") for index in range(many)),
             *(edge(f"s{index}", f"s{index + 1}") for index in range(many - 1))]
    definitions.check(_counted(nodes, edges), full=False)
    assert Edge.looks < 30 * many * many


def test_a_run_to_a_step_finds_its_way_in_time_with_the_size_of_the_workflow():
    many = 300
    nodes = [node("m", "manualTrigger", "Start"), *(node(f"s{index}", "set", f"Set {index}") for index in range(many))]
    flow = _counted(nodes, [edge("m", "s0"), *(edge(f"s{index}", f"s{index + 1}") for index in range(many - 1))])
    assert len(walk.members_of(flow, "m", f"s{many - 1}")) == many + 1
    assert Edge.looks < 60 * many


@pytest.mark.parametrize(("starts", "back", "found"), [
    (["a"], False, {"a", "b", "c", "d"}), (["c"], False, {"b", "c", "d"}), (["d"], True, {"d", "c", "b", "a", "x"}),
    (["x"], False, {"x", "d", "b", "c"}), ([], False, set()), (["nowhere"], False, {"nowhere"})])
def test_the_steps_connections_lead_to_and_from(starts, back, found):
    edges = [edge("a", "b"), edge("b", "c"), edge("c", "d"), edge("d", "b"), edge("x", "d")]  # with a circle
    assert loops.reached(starts, edges, back=back) == found


@pytest.mark.parametrize("cases", ["²", "9" * 5000, "", "0", "11", None, 3, ["x"], {"a": 1}])
def test_an_old_switch_with_an_odd_number_of_cases_gets_the_usual_four(cases):
    old = {**node("s", "switch", "Switch", {"cases": cases, "case1": "yes"}), "type_version": 1}
    rows = step_versions.upgrade(definition([old], []))["nodes"][0]["params"]["cases"]
    assert [row["id"] for row in rows] == ["1", "2", "3", "4"] and rows[0]["value"] == "yes"


@pytest.mark.parametrize(("sent", "read"), [
    (r'"caf\u00e9 \ud83d\ude00"', "café 😀"), (r'"\ud83d"', "�"), (r'"a\ude00b"', "a�b"), (r'"\\ud83d"', r"\ud83d"),
    (r'{"\ud83d": ["\udead", 1]}', {"�": ["�", 1]}), (b'"\xed\xa0\xbd"', "�"), ("한글".join('""').encode(), "한글"),
    ('"\ud83d"', "�"), ("\"\\ud83d\"".encode("utf-16"), "�")])
def test_half_of_a_character_becomes_the_sign_for_one_nobody_can_read(sent, read):
    assert strict_json.loads(sent) == read


def test_a_workflow_with_half_of_a_character_is_kept_and_shown(client):
    people, ids = build(client.app.state.database)
    sign_in(client, people["mia"])
    flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", {"mode": "json", "json": "HALF"})],
                      [edge("m", "s")])
    body = json.dumps({"base_version": 1, "definition": flow}).replace("HALF", r"cut \ud83d")
    page = f"/api/v1/workflows/{ids['Invoices']}/draft"
    kept = client.put(page, content=body, headers={**API, "Content-Type": "application/json"})
    assert kept.status_code == 200, kept.text
    shown = client.get(page)
    assert shown.status_code == 200 and "cut �" in shown.text
    made = client.post("/api/v1/workflows", headers={**API, "Content-Type": "application/json"},
                       content=json.dumps({"name": "HALF", "project_id": ids["finance"]}).replace("HALF", r"Cut \ud83d"))
    assert made.status_code == 201 and made.json()["name"] == "Cut �"


@pytest.mark.parametrize(("text", "read"), [
    ("\ud83d\ude00 café", "😀 café"), ("cut \ud83d", "cut �"), ("\ude00\ud83d", "��"), ("a\ud83db", "a�b"), ("Žluťoučký 😀", "Žluťoučký 😀"), ("", "")])
def test_two_halves_that_belong_together_are_the_character(text, read):
    assert strict_json.whole(text) == read


def test_an_emoji_cut_in_two_never_breaks_a_run():
    """A service's refusal held half of one: the run broke, though its step was to go on after a failure."""
    def refused(*_given, **_more):
        raise StepFailed("It said: {detail}", detail="cut \ud83d")

    ended, records = [], []
    for on_error in ("continue", "error_output", "stop"):
        flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", settings={"on_error": on_error})], [edge("m", "s")])
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(nodes.REGISTRY["set"], "run_item", refused)
            ended.append(walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(), on_step=records.append).status)
    assert ended == ["success", "success", "error"]
    assert [one.error["values"]["detail"] for one in records if one.error] == ["cut �"] * 3


@pytest.mark.parametrize(("expression", "given"), [
    (r'{{ "\ud83d\ude80 Deploy" }}', "🚀 Deploy"), (r'{{ "\ud83d\ude80" }} {{ json.a }}', "🚀 1"), (r'{{ {"to": ["\ud83d\ude80"]} }}', {"to": ["🚀"]}),
    (r'{{ "\ud83d" }}', "�")])
def test_an_emoji_written_as_javascript_writes_it(expression, given):
    """It was two signs nobody can read, in an item, and no call could send it."""
    assert default_engine.evaluate(expression, {"json": {"a": 1}}) == given


def test_json_nested_past_every_reading_is_no_json_anywhere():
    deep = "[" * 100_000
    with pytest.raises(StepFailed) as refused:
        form_wait._debug_values({"debug_values": deep})
    assert refused.value.message == form_wait.BAD_DEBUG_VALUES
    assert vaults.fields_in(deep) is None and targets._codes_of(deep, 2) == [503, 503]
