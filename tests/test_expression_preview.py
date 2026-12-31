# SPDX-License-Identifier: AGPL-3.0-or-later
"""The preview of an expression (spec 2026-11-29-flowyard-regex-and-step-data-design.md; plan 18,
Task 9): what `{{ }}` gives for the first item of a step's input in a run, with the outputs of the
steps that ran before it, as the run recorded them; for one who reads the workflow, and only for a
run of that workflow."""
from __future__ import annotations

import json
import time

import pytest
from sqlalchemy import select

from flowyard.models import ExecutionStep, Workflow, utcnow
from flowyard.runs import records
from tests._engine import definition, edge, fields, node
from tests._speed import slower
from tests._world import API, build, sign_in

FLOW = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", None, 200)], [])


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat",
                             trigger_type="manualTrigger", start_node_id="m", definition=FLOW, version_number=None,
                             triggered_by=people["mia"].id)
        for position, (node_id, name, given, outputs) in enumerate((
                ("m", "Start", [], {"main": [{"json": {"id": 7, "mail": "mia@example.com"}}]}),
                ("s", "Set", [{"json": {"a": 2, "note": "Order-12"}}, {"json": {"a": 5}}], {"main": []}))):
            records.add_step(db, run.id, {"position": position, "node_id": node_id, "node_name": name,
                                          "node_type": "set", "status": "success", "started_at": utcnow(),
                                          "finished_at": utcnow(), "duration_ms": 1, "input": given,
                                          "input_count": len(given), "input_shown": len(given), "outputs": outputs,
                                          "output_counts": {"main": len(outputs["main"])},
                                          "outputs_shown": {"main": len(outputs["main"])}, "error": None})
        run_id = run.id
    return client, people, ids, run_id


def preview(client, workflow_id, value, run_id, node_id="s", **more):
    return client.post(f"/api/v1/workflows/{workflow_id}/expression-preview",
                       json={"value": value, "run": run_id, "node": node_id, **more}, headers=API)


def test_the_result_for_the_first_item_with_the_earlier_steps(world):
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    assert preview(client, ids["Invoices"], "{{ json.a * 3 }}", run_id).json() == {"ran": True, "result": "6", "error": None}
    assert preview(client, ids["Invoices"], "{{ steps['Start'][0].mail }}", run_id).json()["result"] == "mia@example.com"
    assert preview(client, ids["Invoices"], "{{ regex_extract(json.note, '\\\\d+') }}", run_id).json()["result"] == "12"
    assert preview(client, ids["Invoices"], "{{ items | length }}", run_id).json()["result"] == "2"
    assert preview(client, ids["Invoices"], "{{ json }}", run_id).json()["result"] == '{"a": 2, "note": "Order-12"}'


def test_a_number_s_setting_shows_the_number_a_run_would_take_or_why_it_takes_none(world):
    """Plan 96; "Order-12" would be shown as if Wait could wait that long."""
    client, people, ids, run_id = world
    sign_in(client, people["mia"])

    def said(value, type="httpRequest", name="timeout_seconds", **more):
        answer = preview(client, ids["Invoices"], value, run_id, number={"type": type, "name": name, **more}).json()
        return answer["result"], answer["error"]

    assert said("{{ json.a * 60 }}") == ("120", None) == said("{{ '120' }}")
    assert said("{{ json.a * 200 }}") == ("300", None)  # what the call gets
    assert said("{{ json.a / 4 }}", "wait", "seconds") == ("0.5", None)
    assert said("{{ json.note }}") == (None, "“Order-12” is not a number.")
    assert said("{{ json.missing }}") == (None, "The value is empty: there is nothing to work with.")
    assert preview(client, ids["Invoices"], "{{ json.note }}", run_id).json()["result"] == "Order-12"  # of any other setting
    for value in (True, [1], {"a": 1}, 5):  # no text: nothing to work out
        assert preview(client, ids["Invoices"], value, run_id, number={"type": "wait", "name": "seconds"}).status_code == 200, value
    # one the step does not take, in the step's words: "Result: 840" stood under "0 to 300", and the run failed at it
    assert said("{{ json.a * 420 }}", "wait", "seconds") == (None, "Wait 0 to 300 seconds.")
    assert said("{{ json.a / 4 }}", "limit", "count") == (None, "Keep 1 to 100 000 items.")
    assert said("{{ json.a * 420 }}", "a.step.nobody.has", "seconds") == ("840", None) == said("{{ json.a * 420 }}", "wait", "nothing")
    # hours or days, as the step has it beside
    assert said("{{ json.a * 20 }}", "approval", "valid_for") == ("40", None) == said("{{ json.a * 20 }}", "approval", "valid_for", unit="hours")
    assert said("{{ json.a * 20 }}", "approval", "valid_for", unit="days") == (None, "Valid for 1 hour to 30 days.")
    assert said("{{ json.a / 4 }}", "formWait", "valid_for") == (None, "Valid for 1 hour to 30 days.")
    assert said("{{ json.a * 420 }}", "approval", "remind_after")[1].startswith("Remind after 1 hour or more")


@pytest.mark.database
def test_no_connection_is_held_while_an_expression_is_worked_out(world, monkeypatch):
    """The account read again, for whose turn it is, took one until the answer: a dozen slow previews held all there were
    (review of the audit's changes)."""
    from flowyard.runs import preview as previews

    client, people, ids, run_id = world
    if client.app.state.database.backend != "postgresql":
        pytest.skip("PostgreSQL's pool")
    lent, real = [], previews.default_engine.evaluate

    def evaluate(*given, **more):
        lent.append(client.app.state.database.engine.pool.checkedout())
        return real(*given, **more)

    monkeypatch.setattr(previews.default_engine, "evaluate", evaluate)
    sign_in(client, people["mia"])
    assert preview(client, ids["Invoices"], "{{ json }}", run_id).json()["error"] is None and lent == [0]


def test_an_error_a_step_that_did_not_run_and_a_long_answer(world):
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    failed = preview(client, ids["Invoices"], "{{ 1 / 0 }}", run_id).json()
    assert failed["result"] is None and "ZeroDivisionError" in failed["error"]
    missing = preview(client, ids["Invoices"], "{{ json.url.split('/').pop() }}", run_id).json()
    assert missing == {"ran": True, "result": None, "error": "There is no “url” in the data."}
    assert preview(client, ids["Invoices"], "{{ json.a }}", run_id, node_id="nope").json() == \
        {"ran": False, "result": None, "error": None}
    long = preview(client, ids["Invoices"], "{{ 'x' * 3000 }}", run_id).json()["result"]
    assert len(long) == 2001 and long.endswith("…")
    refused = preview(client, ids["Invoices"], "x" * 10_001, run_id)
    assert refused.status_code == 422 and "at most 10000 characters" in refused.json()["problems"][0]["message"]
    assert preview(client, ids["Invoices"], "{{ json.a }}" + "x" * 9_988, run_id).status_code == 200


def test_only_who_edits_the_workflow_and_only_its_runs(world):
    """Review of plan 18, I2 and M6: only an editor needs it (a reader would run the server's time);
    a run of another workflow or an id out of range is not found."""
    from tests._world import set_role

    client, people, ids, run_id = world
    sign_in(client, people["otto"])  # Otto does not see Invoices
    assert preview(client, ids["Invoices"], "{{ json.a }}", run_id).status_code == 404
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    assert preview(client, ids["Invoices"], "{{ json.a }}", run_id).status_code == 403
    sign_in(client, people["mia"])
    assert preview(client, ids["Notes"], "{{ json.a }}", run_id).status_code == 404  # a run of another workflow
    assert preview(client, ids["Invoices"], "{{ json.a }}", 2**70).status_code == 404
    assert preview(client, ids["Invoices"], "{{ „čeština“ }}" * 100, run_id).status_code == 200  # no address to outgrow


# --- the workflow in the editor, not the one of the last run (audit of 24. 12. 2026, area A13) ---------------------------

def test_a_body_s_texts_are_worked_out_one_by_one_as_a_run_does(world):
    """A JSON body went as one text, where the quotes of steps["Start"] were no expression: a right body was red."""
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    body = {"to": '{{ steps["Start"][0].mail }}', "count": "{{ json.a }}", "tags": ["{{ json['note'] }}", 7], "plain": "x"}
    shown = preview(client, ids["Invoices"], body, run_id).json()
    assert shown["error"] is None and json.loads(shown["result"]) == {
        "to": "mia@example.com", "count": 2, "tags": ["Order-12", 7], "plain": "x"}


def test_the_editor_s_workflow_is_the_one_told_of(world):
    """A step added since the run said it had not run, one renamed since gave nothing under its new name, and a pin was
    passed over - while the Input panel beside the field showed all three."""
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    flow = ids["Invoices"]
    now = {"into": [["m", "main"]], "names": {"m": "Order", "s": "Set", "new": "New"}}
    assert preview(client, flow, "{{ json.id }}", run_id, "new").json()["ran"] is False  # as the run ran: no such step
    assert preview(client, flow, "{{ json.id }}", run_id, "new", now=now).json()["result"] == "7"
    assert preview(client, flow, '{{ steps["Order"][0].id }}', run_id, "new", now=now).json()["result"] == "7"
    assert preview(client, flow, '{{ steps["Order"][0].id }}', run_id, now=now).json()["result"] == "7"  # one that ran
    assert preview(client, flow, '{{ steps["Start"][0].id }}', run_id, now=now).json()["result"] == "null"  # nobody's name
    pin = {"outputs": {"main": [{"json": {"id": 4711}}]}}
    assert client.put(f"/api/v1/workflows/{flow}/pins/m", json=pin, headers=API).status_code == 200
    asked = '{{ json.id }} {{ steps["Order"][0].id }}'
    assert preview(client, flow, asked, run_id, "new", now=now).json()["result"] == "4711 4711"
    assert preview(client, flow, asked, None, "new", now=now).json()["result"] == "4711 4711"  # nothing ran yet
    assert preview(client, flow, "{{ json.id }}", run_id, "new").json()["ran"] is False  # a run's own window: no pins
    unconnected = {"into": [], "names": now["names"]}
    assert preview(client, flow, asked, run_id, "new", now=unconnected).json()["ran"] is False


def test_the_inputs_of_a_step_come_in_the_order_the_editor_joins_them(world):
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    names = {"m": "Order", "n": "Other", "new": "New"}
    pin = {"outputs": {"main": [{"json": {"id": 1}}], "error": [{"json": {"id": 2}}]}}
    assert client.put(f"/api/v1/workflows/{ids['Invoices']}/pins/n", json=pin, headers=API).status_code == 200
    now = {"into": [["n", "error"], ["m", "main"], ["n", "main"], ["gone", "main"]], "names": names}
    shown = preview(client, ids["Invoices"], "{{ items | map(attribute='id') | list }}", run_id, "new", now=now).json()
    assert shown["result"] == "[2, 7, 1]"


# --- origin: the item of a step this one was made of (plan 89, task 8) ----------------------------------------------------

def _run_of(client, people, workflow_id, flow):
    from tests.test_run_to_a_step import run_now, start

    run_id = start(client, people["mia"], workflow_id, flow)
    assert run_now(client, run_id)[0] == "success"
    return run_id


def test_the_item_a_step_s_first_one_was_made_of(world):
    client, people, ids, _run_id = world
    rows = "{{ [{'id': 1, 'name': 'Ada'}, {'id': 2, 'name': 'Bob'}] }}"
    keep = {"keep_others": False}
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "set", "List", fields(("all", rows)), 100), node("p", "splitOut", "People", {"field": "all"}, 200),
                       node("f", "filter", "Not Ada", {"conditions": [{"left": "{{ json.id }}", "operator": "greater", "right": "1"}]}, 300),
                       node("n", "set", "New", {**fields(("n", "{{ json.id }}")), **keep}, 400), node("w", "aggregate", "All", {"mode": "items", "name": "rows"}, 500),
                       node("e", "loop", "Each", {"batch_size": 1}, 600), node("i", "set", "In", fields(("x", "1")), 700), node("b", "set", "Behind", None, 800)],
                      [edge("m", "l"), edge("l", "p"), edge("p", "f"), edge("f", "n"), edge("p", "w"), edge("n", "e"), edge("e", "i", "batch"),
                       {**edge("i", "e"), "input": "back"}, edge("e", "b", "done")])
    sign_in(client, people["mia"])
    where = ids["Invoices"]
    run_id = _run_of(client, people, where, flow)

    def shown(value, node_id, **more):
        found = preview(client, where, value, run_id, node_id, **more).json()
        return found["result"] if found["error"] is None else found["error"]

    asked = '{{ origin["People"].name }}'
    assert [shown(asked, one) for one in ("f", "n", "e", "i", "b")] == ["Ada", "Bob", "Bob", "Bob", "Bob"]
    assert shown('{{ origin["Start"] }}', "w") == "{}"
    names = {one["id"]: one["name"] for one in flow["nodes"]} | {"new": "Added"}
    assert shown(asked, "new", now={"into": [["n", "main"]], "names": names}) == "Bob"  # a step added since
    behind_all = shown(asked, "new", now={"into": [["w", "main"]], "names": names})
    assert "does not come from one item of “People”" in behind_all
    # from behind a loop: a run has the items of its last batch there, which may be all of them
    assert "which item of “In”" in shown('{{ origin["In"].x }}', "b") and shown('{{ origin["In"].x }}', "new", now={"into": [["i", "main"]], "names": names}) == "1"
    renamed = {"into": [["e", "done"]], "names": names | {"i": "Renamed"}}  # in the editor, since the run
    assert "which item of “Renamed”" in shown('{{ origin["Renamed"].x }}', "b", now=renamed)
    assert "gave nothing before this step" in shown('{{ origin["Nobody"].x }}', "n")
    pin = {"outputs": {"main": [{"json": {"n": 9}}]}}  # as many as came: each of the one with its number
    assert client.put(f"/api/v1/workflows/{where}/pins/n", json=pin, headers=API).status_code == 200
    assert shown('{{ json.n }} {{ origin["People"].name }}', "new", now={"into": [["n", "main"]], "names": names}) == "9 Bob"


def several(client, flow, values, run_id, node="s", **more):
    return client.post(f"/api/v1/workflows/{flow}/expression-preview", json={"values": values, "run": run_id, "node": node, **more}, headers=API)


def test_several_values_are_worked_out_in_one_call(world):
    """Plan 91: the window of a value shows what each of its changes gives."""
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    flow = ids["Invoices"]
    answer = several(client, flow, ["{{ json.a }}", "{{ json.a | plus(1) }}", "{{ json.gone | plus(1) }}", "{{ [json.a, 'x'] }}", "{{ json }}", "{{ json.gone }}", "{{ json.a > 1 }}", "plain", "", "{{ json.a }} pcs",
                                     5, "{{ 1 / 3 }}"], run_id).json()
    assert answer["ran"] is True and answer["items"] == 2
    assert [(one["result"], one["kind"]) for one in answer["results"]] == [
        ("2", "number"), ("3", "number"), (None, None), ('[2, "x"]', "list"), ('{"a": 2, "note": "Order-12"}', "object"), ("", "empty"), ("true", "yes/no"), ("plain", "text"), ("", "text"), ("2 pcs", "text"),
        ("5", "number"), ("0.3333333333333333", "number")]
    assert [one["error"] for one in answer["results"]] == [None, None, "There is no “gone” in the data.", *[None] * 9]
    assert several(client, flow, [], run_id).json() == {"ran": True, "items": 2, "results": []}
    assert several(client, flow, ["{{ json.a }}"], run_id, item=1).json()["results"][0]["result"] == "5"
    assert several(client, flow, ["{{ json.a }}"], None).json() == {"ran": False, "items": 0, "results": []}
    without = several(client, flow, ["a, b", "{{ 'a, b' | split(', ') }}", "{{ now | date('YYYY') | length }}"], None).json()  # nothing ran, nothing is asked of the data
    assert without["ran"] is True and without["items"] == 0 and [one["result"] for one in without["results"]] == ["a, b", '["a", "b"]', "4"]
    assert several(client, flow, ["{{ now }}", '{{ steps["Start"][0].id }}'], None).json()["ran"] is False
    for text in ("the items", "{{ 'json items' | upper }}", "items of {{ 'origin' }}"):  # a word is no question
        assert several(client, flow, [text], None).json()["ran"] is True, text
    assert several(client, flow, ["x"] * 61, run_id).status_code == 422 and several(client, flow, ["x" * 30_000, "y" * 30_000], run_id).status_code == 422
    sign_in(client, people["otto"])
    assert several(client, flow, ["{{ json.a }}"], run_id).status_code in (403, 404)


def test_a_step_no_item_reached_has_nothing_to_show(world):
    client, people, ids, _run_id = world
    sign_in(client, people["mia"])
    assert client.put(f"/api/v1/workflows/{ids['Invoices']}/pins/m", json={"outputs": {"main": []}}, headers=API).status_code == 200
    now = {"into": [["m", "main"]], "names": {"m": "Order", "new": "New"}}
    asked = several(client, ids["Invoices"], ["{{ json.id }}"], None, "new", now=now).json()
    assert asked == {"ran": False, "items": 0, "results": []}
    assert several(client, ids["Invoices"], ["{{ now }}"], None, "new", now=now).json()["ran"] is True


def test_a_preview_of_another_item(world):
    client, people, ids, _run_id = world
    sign_in(client, people["mia"])
    now = {"into": [["m", "main"]], "names": {"m": "Order", "s": "Set"}}
    pin = {"outputs": {"main": [{"json": {"id": number}} for number in (7, 8, 9)]}}
    assert client.put(f"/api/v1/workflows/{ids['Invoices']}/pins/m", json=pin, headers=API).status_code == 200
    asked = ["{{ json.id }}", "{{ index }}", '{{ origin["Order"].id }}', '{{ steps["Order"][0].id }}']
    for item, expected in ((0, ["7", "0", "7", "7"]), (2, ["9", "2", "9", "7"]), (5, ["9", "2", "9", "7"])):  # past the last: the last one
        answer = several(client, ids["Invoices"], asked, None, "new", now={**now, "into": [["m", "main"]], "names": {**now["names"], "new": "New"}}, item=item).json()
        assert [one["result"] for one in answer["results"]] == expected and answer["items"] == 3, item
    assert several(client, ids["Invoices"], asked, None, "new", now=now, item=-1).status_code == 422


def test_an_item_of_a_loop_reads_the_batch_it_was_in(world):
    """The records join the batches: `index` and `items` told of all of them, a run has those of the batch (review of plan 91)."""
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    asked = "{{ json.id }}: {{ index }} of {{ items | length }}, {{ steps['Each'] | length }}, {{ items[0].id }}"
    rows = "{{ [{'id': 1}, {'id': 2}, {'id': 3}, {'id': 4}, {'id': 5}] }}"
    def flow(size, only="true"):
        return definition([node("m", "manualTrigger", "Start"), node("l", "set", "List", fields(("all", rows)), 100), node("p", "splitOut", "Rows", {"field": "all"}, 200),
                           node("e", "loop", "Each", {"batch_size": size}, 300), node("a", "set", "Asks", fields(("said", asked)), 400),
                           node("f", "filter", "Some", {"conditions": [{"left": "{{ json.id }}", "operator": "greater", "right": only}]}, 500), node("b", "set", "Asks too", fields(("said", asked)), 600)],
                          [edge("m", "l"), edge("l", "p"), edge("p", "e"), edge("e", "a", "batch"), edge("a", "f"), edge("f", "b"), {**edge("b", "e"), "input": "back"}])

    def both(run_id, node_id):
        """[what the run gave each item, what the preview says of it]"""
        with client.app.state.database.session() as db:
            ran = [one["json"]["said"] for one in db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == run_id, ExecutionStep.node_id == node_id)).outputs["main"]]
        answers = [several(client, where, [asked], run_id, node_id, item=item) for item in range(len(ran))]
        assert all(one.status_code == 200 for one in answers), answers[0].text
        return ran, [one.json()["results"][0]["result"] for one in answers]

    run_id = _run_of(client, people, where, flow(2, "0"))
    for node_id in ("a", "b"):
        ran, said = both(run_id, node_id)
        assert ran == ["1: 0 of 2, 2, 1", "2: 1 of 2, 2, 1", "3: 0 of 2, 2, 3", "4: 1 of 2, 2, 3", "5: 0 of 1, 1, 5"] == said
    run_id = _run_of(client, people, where, flow("{{ (items | length) - 3 }}", "0"))  # as many as the run made of it, which it says in its console
    for node_id in ("a", "b"):
        ran, said = both(run_id, node_id)
        assert ran == ["1: 0 of 2, 2, 1", "2: 1 of 2, 2, 1", "3: 0 of 2, 2, 3", "4: 1 of 2, 2, 3", "5: 0 of 1, 1, 5"] == said
    with client.app.state.database.session() as db:
        logs = {one.node_id: one.log for one in db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run_id))}
    assert logs["e"] == [{"message": "Items in a batch: {size}", "values": {"size": 2}}] and logs["a"] is None
    run_id = _run_of(client, people, where, flow(3, "1"))
    ran, said = both(run_id, "a")
    assert ran == said and ran[-1] == "5: 1 of 2, 2, 4"
    ran, said = both(run_id, "b")  # some did not come: what each item was made of says of which batch it is
    assert ran == said and ran[0] == "2: 0 of 2, 3, 2" and ran[-1] == "5: 1 of 2, 2, 4"


def test_conditions_say_what_the_run_makes_of_them(world):
    """Plan 92: the window of a condition says for each item whether it is met, by what a run compares."""
    from flowyard.nodes.conditions import OPERATORS, compare

    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    flow = ids["Invoices"]
    asked = [{"left": "{{ json.a }}", "operator": one, "right": "2"} for one in OPERATORS] + [{"left": "{{ json.note }}", "operator": "contains", "right": "{{ 'der' }}"}, {"left": "{{ json.gone }}", "operator": "is_empty", "right": ""}]
    for item, value in enumerate((2, 5)):
        answer = several(client, flow, ["{{ json.a }}"], run_id, item=item, conditions=asked).json()
        assert [one["holds"] for one in answer["conditions"][:len(OPERATORS)]] == [compare(one, value, "2") for one in OPERATORS]
        assert answer["conditions"][0] == {"operator": "equals", "holds": value == 2, "left": {"result": str(value), "kind": "number"}, "right": {"result": "2", "kind": "text"}, "error": None, "met": 1, "failed": 0}
        assert answer["results"][0]["result"] == str(value)
    first = several(client, flow, [], run_id, conditions=asked).json()["conditions"][-2:]
    assert first == [{"operator": "contains", "holds": True, "left": {"result": "Order-12", "kind": "text"}, "right": {"result": "der", "kind": "text"}, "error": None, "met": 1, "failed": 0},
                     {"operator": "is_empty", "holds": True, "left": {"result": "", "kind": "empty"}, "right": {"result": "", "kind": "text"}, "error": None, "met": 2, "failed": 0}]  # nothing is no empty text: they are not equal
    # what cannot be compared, or worked out, is said, and is no "no"
    told = several(client, flow, [], run_id, conditions=[{"left": "{{ json.a }}", "operator": "greater", "right": "{{ json.note }}"}, {"left": "{{ json.a }}", "operator": "matches", "right": "("}, {"left": "{{ json.none | plus(1) }}", "operator": "equals", "right": ""},
                                                         {"left": "{{ json.a }}", "operator": "is_empty", "right": "{{ json.gone | plus(1) }}"}]).json()["conditions"]
    assert [one["holds"] for one in told] == [None] * 4 and told[0]["error"] == "“2” and “Order-12” cannot be compared with “is greater than”." and [told[0][side]["result"] for side in ("left", "right")] == ["2", "Order-12"]
    assert "regular expression" in told[1]["error"] and [told[2][side] for side in ("left", "right")] == [None, None] and told[3]["left"]["result"] == "2" and told[3]["right"] is None
    assert [one["error"] for one in told[2:]] == ["There is no “none” in the data.", "There is no “gone” in the data."]
    assert "conditions" not in several(client, flow, ["x"], run_id).json()


def test_conditions_have_the_bounds_and_rights_of_values(world):
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    flow = ids["Invoices"]
    one = {"left": "{{ json.a }}", "operator": "equals", "right": "2"}
    assert several(client, flow, [], run_id, conditions=[one] * 61).status_code == 422
    assert several(client, flow, ["x" * 25_000], run_id, conditions=[{**one, "right": "y" * 25_000}]).status_code == 422
    assert several(client, flow, [], run_id, conditions=[{**one, "operator": "resembles"}]).status_code == 422
    assert several(client, flow, [], None, conditions=[one]).json() == {"ran": False, "items": 0, "results": [], "conditions": [], "counted": None, "together": None}
    assert several(client, flow, [], None, conditions=[{**one, "left": "2"}]).json()["conditions"][0]["holds"] is True
    sign_in(client, people["otto"])
    assert several(client, flow, [], run_id, conditions=[one]).status_code in (403, 404)


ODD = "{{ [{'id': 1, 'v': 12.5}, {'id': 2, 'v': '7'}, {'id': 3, 'v': none}, {'id': 4, 'v': 'abc'}, {'id': 5}, {'id': 6, 'v': [1, 'a']}, {'id': 7, 'v': '1 250,50'}, {'id': 8, 'v': true}] }}"


def _sorted_flow(ways, *, batch=None):
    """Start, a list, its rows, and the steps {id: (type, params)} behind them, each of all of the rows; with `batch` within a loop."""
    source = "e" if batch else "p"
    nodes = [node("m", "manualTrigger", "Start"), node("l", "set", "List", fields(("all", ODD)), 100), node("p", "splitOut", "Rows", {"field": "all"}, 200),
             *([node("e", "loop", "Each", {"batch_size": batch}, 300)] if batch else []), *(node(one, kind, one, params, 400) for one, (kind, params) in ways.items())]
    edges = [edge("m", "l"), edge("l", "p"), *([edge("p", "e")] if batch else []), *(edge(source, one, *(["batch"] if batch else [])) for one in ways)]
    if batch:
        edges.append({**edge(next(iter(ways)), "e", "true"), "input": "back"})
    return definition(nodes, edges)


def _gave(client, run_id, node_id):
    with client.app.state.database.session() as db:
        step = db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == run_id, ExecutionStep.node_id == node_id))
        return {output: count for output, count in step.output_counts.items() if count}


def test_so_many_items_meet_the_conditions_as_a_run_lets_through(world):
    """Plan 93: what the preview counts is what IF, Filter and Switch do with the same items."""
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    rows = [{"left": "{{ json.v }}", "operator": "is_not_empty", "right": ""}, {"left": "{{ json.id }}", "operator": "less", "right": "6"}, {"left": "{{ json.v }}", "operator": "contains", "right": "a"}]
    cases = [{"id": "1", "operator": "is_empty", "value": ""}, {"id": "3", "operator": "contains", "value": "a"}, {"id": "2", "operator": "equals", "value": "{{ json.v }}"}, {"id": "4", "operator": "equals", "value": ""}]
    switch = {"value": "{{ json.v }}", "cases": cases, "other": True}
    groups = [rows[0], {**rows[1], "right": "3"}, {**rows[2], "group": 2}]
    run_id = _run_of(client, people, where, _sorted_flow({
        "all": ("if", {"conditions": rows, "combine": "all"}), "any": ("if", {"conditions": rows, "combine": "any"}), "each": ("filter", {"conditions": rows[:1], "combine": "all"}),
        "or": ("if", {"conditions": groups, "combine": "all"}), "and": ("if", {"conditions": groups, "combine": "any"}),
        "s": ("switch", switch), "o": ("switch", {**switch, "cases": cases[:2], "other": False})}))
    told = several(client, where, [], run_id, "all", conditions=rows, combine="all").json()
    assert told["counted"] == {"of": 8, "all": 8, "met": _gave(client, run_id, "all")["true"], "failed": 0} and told["items"] == 8
    assert [(one["met"], one["failed"]) for one in told["conditions"]] == [(6, 0), (5, 0), (2, 0)]
    assert several(client, where, [], run_id, "any", conditions=rows, combine="any").json()["counted"]["met"] == _gave(client, run_id, "any")["true"]
    for node_id, combine, holds, by_group in (("or", "all", True, {"1": True, "2": False}), ("and", "any", False, {"1": True, "2": False})):
        found = several(client, where, [], run_id, node_id, conditions=groups, combine=combine).json()
        assert found["counted"]["met"] == _gave(client, run_id, node_id)["true"] and found["together"] == {"holds": holds, "groups": by_group}, node_id
    assert told["together"] == {"holds": False, "groups": {"1": False}}
    assert several(client, where, [], run_id, "each", conditions=rows[:1]).json()["counted"]["met"] == _gave(client, run_id, "each")["main"] == 6
    for node_id, asked in (("s", switch), ("o", {**switch, "cases": cases[:2], "other": False})):
        found = several(client, where, [], run_id, node_id, switch=asked).json()
        assert found["routes"] == _gave(client, run_id, node_id) and found["counted"] == {"of": 8, "all": 8, "met": None, "failed": 0}, node_id
    assert "routes" not in told and "counted" not in several(client, where, ["x"], run_id, "all").json()


def test_each_item_of_a_loop_is_counted_as_its_batch_had_it(world):
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    rows = [{"left": "{{ index }}", "operator": "equals", "right": "0"}, {"left": "{{ items | length }}", "operator": "equals", "right": "3"}]
    run_id = _run_of(client, people, where, _sorted_flow({"i": ("if", {"conditions": rows, "combine": "all"})}, batch=3))
    told = several(client, where, [], run_id, "i", conditions=rows).json()
    assert [one["met"] for one in told["conditions"]] == [3, 6] and told["counted"]["met"] == _gave(client, run_id, "i")["true"] == 2


def test_items_that_cannot_be_told_are_counted_apart(world):
    """A run would stop at them: they are no "not met"."""
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    pin = {"outputs": {"main": [{"json": {"n": one}} for one in (5, 20, None, "x", 30)]}}
    assert client.put(f"/api/v1/workflows/{where}/pins/m", json=pin, headers=API).status_code == 200
    now = {"into": [["m", "main"]], "names": {"m": "Order", "new": "New"}}
    rows = [{"left": "{{ json.n }}", "operator": "greater", "right": "10"}, {"left": "{{ json.n | plus(1) }}", "operator": "less", "right": "25"}]
    told = several(client, where, [], None, "new", now=now, conditions=rows, combine="any").json()
    assert [(one["met"], one["failed"]) for one in told["conditions"]] == [(3, 1), (2, 2)]  # "x" is after "10" by its letters
    assert told["counted"] == {"of": 5, "all": 5, "met": 3, "failed": 2}
    failing = several(client, where, [], None, "new", now=now, conditions=[rows[0], {**rows[1], "group": 2}], item=3).json()
    assert failing["together"] == {"holds": None, "groups": {"1": True, "2": None}} and failing["counted"]["failed"] == 2  # a run stops at it
    found = several(client, where, [], None, "new", now=now, switch={"value": "{{ json.n | plus(1) }}", "cases": [{"id": "1", "operator": "greater", "value": "10"}], "other": True}).json()
    assert found["routes"] == {"1": 2, "other": 1} and found["counted"] == {"of": 5, "all": 5, "met": None, "failed": 2}
    # one item: the sentence says it all
    assert client.put(f"/api/v1/workflows/{where}/pins/m", json={"outputs": {"main": [{"json": {"n": 5}}]}}, headers=API).status_code == 200
    one = several(client, where, [], None, "new", now=now, conditions=rows).json()
    assert one["counted"] is None and one["conditions"][0]["met"] is None
    # but where Switch sends it nothing else says
    cases = [{"id": "1", "operator": "equals", "value": "7"}, {"id": "2", "operator": "equals", "value": "5"}]
    for value, other, routes, failed in (("{{ json.n }}", False, {"2": 1}, 0), ("{{ json.n + 1 }}", False, {}, 0), ("{{ json.n + 1 }}", True, {"other": 1}, 0), ("{{ json.gone + 1 }}", True, {}, 1)):
        found = several(client, where, [], None, "new", now=now, switch={"value": value, "cases": cases, "other": other}).json()
        assert found["routes"] == routes and found["counted"] == {"of": 1, "all": 1, "met": None, "failed": failed}


def test_of_a_record_that_kept_a_part_the_whole_is_told(world):
    client, people, ids, _run_id = world
    sign_in(client, people["mia"])
    with client.app.state.database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat", trigger_type="manualTrigger", start_node_id="m", definition=FLOW, version_number=None, triggered_by=people["mia"].id)
        given = [{"json": {"a": number}} for number in range(3)]
        for position, (node_id, came, gave) in enumerate((("m", [], given), ("s", given, []))):
            records.add_step(db, run.id, {"position": position, "node_id": node_id, "node_name": node_id, "node_type": "set", "status": "success", "started_at": utcnow(), "finished_at": utcnow(), "duration_ms": 1,
                                          "input": came, "input_count": 25 if came else 0, "input_shown": len(came), "outputs": {"main": gave}, "output_counts": {"main": 25 if gave else 0}, "outputs_shown": {"main": len(gave)}, "error": None})
        run_id = run.id
    rows = [{"left": "{{ json.a }}", "operator": "greater", "right": "0"}]
    assert several(client, ids["Invoices"], [], run_id, conditions=rows).json()["counted"] == {"of": 3, "all": 25, "met": 2, "failed": 0}
    now = {"into": [["m", "main"]], "names": {"m": "Start", "new": "New"}}  # a step added since
    assert several(client, ids["Invoices"], [], run_id, "new", now=now, conditions=rows).json()["counted"] == {"of": 3, "all": 25, "met": 2, "failed": 0}


def test_counting_takes_its_time_and_no_more(world, monkeypatch):
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    pin = {"outputs": {"main": [{"json": {"n": number, "t": "a" * 40 + "b"}} for number in range(4000)]}}
    assert client.put(f"/api/v1/workflows/{where}/pins/m", json=pin, headers=API).status_code == 200
    now = {"into": [["m", "main"]], "names": {"m": "Order", "new": "New"}}
    even = {"left": "{{ json.n % 2 }}", "operator": "equals", "right": "0"}
    monkeypatch.setattr("flowyard.runs.counting.COUNTING", 60.0)
    assert several(client, where, [], None, "new", now=now, conditions=[even]).json()["counted"] == {"of": 4000, "all": 4000, "met": 2000, "failed": 0}
    monkeypatch.setattr("flowyard.runs.counting.COUNTING", 0.05)
    slow = {"left": "{{ json.t }}", "operator": "matches", "right": "(a|aa)+$"}
    for hard, most in (([even] * 30, 3999), ([slow], 0)):  # of the second not even the first one in the time: nothing is told of it
        began = time.monotonic()
        told = several(client, where, [], None, "new", now=now, conditions=hard).json()["counted"] or {"of": 0, "failed": 0}
        assert time.monotonic() - began < 3 * slower() and told["of"] <= most and told["failed"] == 0, (hard[0], told)


def test_counting_ends_by_the_clock_too(monkeypatch):
    """Every match of a regular expression lets the other threads go on and waits for its turn again: beside two runs half a second of the
    processor took half a minute (review of plans 93 and 94)."""
    from flowyard.runs import counting

    class Clock:  # the processor does nothing while a thread waits
        now = 0.0

        @staticmethod
        def thread_time():
            return 0.0

        @classmethod
        def monotonic(cls):
            return cls.now

    def context(index):
        Clock.now += 0.05
        return {"json": {"n": index}}

    monkeypatch.setattr(counting, "time", Clock)
    given = counting.Input([{}] * 1000, 1000, context)
    [one], told = counting.met(given, [{"left": "{{ json.n }}", "operator": "less", "right": "5", "group": 1}], "all")
    assert told["all"] == 1000 and 10 <= told["of"] <= 30 and one["met"] == 5 and Clock.now <= 4 * counting.COUNTING


def test_an_item_the_time_cut_is_not_counted(world, monkeypatch):
    """The library measures a match by the processor of the whole process: beside another thread it ended before the evaluation's time was
    gone, and the item it was cut at was said to be one no run could work out (review of plans 93 and 94)."""
    from flowyard.engine import patterns

    class Cut:
        @staticmethod
        def search(text, timeout, concurrent):
            if text == "x5":
                raise TimeoutError
            return text != "x1" or None

    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    pin = {"outputs": {"main": [{"json": {"t": f"x{number}"}} for number in range(10)]}}
    assert client.put(f"/api/v1/workflows/{where}/pins/m", json=pin, headers=API).status_code == 200
    now = {"into": [["m", "main"]], "names": {"m": "Order", "new": "New"}}
    monkeypatch.setattr(patterns, "_compiled", lambda pattern: (Cut, patterns.TIMEOUT))
    told = several(client, where, [], None, "new", now=now, conditions=[{"left": "{{ json.t }}", "operator": "matches", "right": "x"}]).json()
    assert told["counted"] == {"of": 5, "all": 10, "met": 4, "failed": 0} and told["conditions"][0]["holds"] is True


PLACED = {"index": ("{{ index }}", "equals", "0"), "items": ("{{ items | length }}", "greater", "2"), "first": ("{{ json.id }}", "equals", "{{ items[0].id }}"),
          "origin": ('{{ origin["Rows"].id }}', "greater", "3"), "came": ('{{ origin["Some"].id }}', "greater", "3"), "far": ('{{ steps["Rows"] | length }}', "equals", "8"), "near": ('{{ steps["Some"] | length }}', "greater", "2"),
          "which": ("{{ steps[json.which or 'Some'] | length }}", "greater", "2"), "own": ("{{ json.id }}", "greater", "3")}


def _asking(source, output, only=PLACED):
    """An IF for each of the questions, all behind one output; one that fails for an item goes on."""
    asks = {name: {"conditions": [dict(zip(("left", "operator", "right"), PLACED[name], strict=True))], "combine": "all"} for name in only}
    nodes = [node(name, "if", name, params, 600, 100 * at, settings={"on_error": "error_output"}) for at, (name, params) in enumerate(asks.items())]
    return nodes, [edge(source, name, output) for name in asks]


def _counted(client, where, run_id, source, *, added=False, only=PLACED):
    """{question: what is said to meet it}, each the same as the run gave, or nothing (None). `added`: of a step added since the run."""
    found = {}
    names = {"m": "Start", "p": "Rows", "e": "Each", "g": "Inner", "f": "Some", "new": "New"}
    for name in only:
        row = dict(zip(("left", "operator", "right"), PLACED[name], strict=True))
        at = {"node": "new", "now": {"into": [source], "names": names}} if added else {"node": name}
        answer = several(client, where, [], run_id, at.pop("node"), conditions=[row], **at).json()
        [found[name]] = [one["met"] for one in answer["conditions"]]
        gave = _gave(client, run_id, name)
        assert found[name] in (None, gave.get("true", 0)) and answer["counted"]["met"] == found[name], (name, answer["counted"], gave)
        assert found[name] is None or answer["counted"]["failed"] == gave.get("error", 0), (name, answer["counted"], gave)
    return found


@pytest.mark.parametrize("added", (False, True), ids=("ran", "added since"))
def test_nothing_is_counted_that_the_records_do_not_tell(world, added):
    """They join the batches of a loop, and do not keep which items came of which: "1 of 5" and "cannot be worked out: 5" stood beside
    a run that let two through and failed at none (review of plans 93 and 94)."""
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    start = [node("m", "manualTrigger", "Start"), node("l", "set", "List", fields(("all", ODD)), 100), node("p", "splitOut", "Rows", {"field": "all"}, 200)]
    lead = [edge("m", "l"), edge("l", "p")]
    some = node("f", "filter", "Some", {"conditions": [{"left": "{{ json.id }}", "operator": "greater", "right": "1"}]}, 400)
    back = {**edge("own", "e", "true"), "input": "back"}

    def ran(size, inner=None):
        asks, into = _asking("f", "main")
        nodes, edges = [*start, node("e", "loop", "Each", {"batch_size": size}, 300), some, *asks], [*lead, edge("p", "e"), edge("e", "f", "batch"), *into, back]
        if inner:
            nodes.append(node("g", "loop", "Inner", {"batch_size": inner}, 350))
            edges = [*lead, edge("p", "e"), edge("e", "g", "batch"), edge("g", "f", "batch"), *into, {**edge("own", "g", "true"), "input": "back"}, {**edge("g", "e", "done"), "input": "back"}]
        return _run_of(client, people, where, definition(nodes, edges))

    for size, inner in ((3, None), (20, None), (20, 20)):  # one batch is all there is, also of a loop in a loop
        told = _counted(client, where, ran(size, inner), ["f", "main"], added=added)
        # a name that is worked out may be that of a step further on, which gave what it did in the batch before
        assert {name for name, one in told.items() if one is None} == ({"which"} if size == 3 and not added else set()), (size, inner)
    told = _counted(client, where, ran(5, 2), ["f", "main"], added=added)  # two loops run many times: which batch it was nobody can tell
    assert told == {name: None for name in PLACED} | {"far": 7, "own": 5, "came": 5, "origin": 5}
    # one made of all the others of its batch: the run itself does not say of which it was made
    asks, into = _asking("a", "main", ["index", "items", "near"])
    flow = definition([*start, node("e", "loop", "Each", {"batch_size": 3}, 300), some, node("a", "aggregate", "Together", {"mode": "items", "name": "rows"}, 500), *asks],
                      [*lead, edge("p", "e"), edge("e", "f", "batch"), edge("f", "a"), *into, {**edge("index", "e", "true"), "input": "back"}])
    assert _counted(client, where, _run_of(client, people, where, flow), ["a", "main"], added=added, only=["index", "items", "near"]) == {"index": None, "items": None, "near": None}
    # behind a loop in a loop: as many came from its steps as to this one, but a run reads there its last batch alone
    asks, into = _asking("g", "done", ["near", "own"])
    flow = definition([*start, node("e", "loop", "Each", {"batch_size": 5}, 300), node("g", "loop", "Inner", {"batch_size": 2}, 350), {**some, "type": "set", "params": {}}, *asks],
                      [*lead, edge("p", "e"), edge("e", "g", "batch"), edge("g", "f", "batch"), {**edge("f", "g"), "input": "back"}, *into, back])
    assert _counted(client, where, _run_of(client, people, where, flow), ["g", "done"], added=added, only=["near", "own"]) == {"near": None, "own": 5}
    # beside a step there: an item of a batch by itself is everybody's of that batch
    asks, into = _asking("g", "batch", ["came", "origin", "own"])
    flow = definition([*start, node("e", "loop", "Each", {"batch_size": 5}, 300), node("g", "loop", "Inner", {"batch_size": 2}, 350), {**some, "type": "set", "params": {}}, *asks],
                      [*lead, edge("p", "e"), edge("e", "g", "batch"), edge("g", "f", "batch"), {**edge("f", "g"), "input": "back"}, *into, {**edge("g", "e", "done"), "input": "back"}])
    assert _counted(client, where, _run_of(client, people, where, flow), ["g", "batch"], added=added, only=["came", "origin", "own"]) == {"came": None, "origin": 5, "own": 5}
    # behind the loop's Done: of the steps in it a run has the last batch
    behind, into = _asking("e", "done")
    flow = definition([*start, node("e", "loop", "Each", {"batch_size": 3}, 300), some, *behind], [*lead, edge("p", "e"), edge("e", "f", "batch"), {**edge("f", "e"), "input": "back"}, *into])
    told = _counted(client, where, _run_of(client, people, where, flow), ["e", "done"], added=added)
    assert [name for name, one in told.items() if one is None] == ["came", "near", "which"]  # the items of the last batch know it


MIDDLE = {"if": ({"conditions": [{"left": "{{ json.id % 2 }}", "operator": "equals", "right": "1"}], "combine": "all"}, ("true", "false")),
          "switch": ({"value": "{{ json.id % 3 }}", "cases": [{"id": "1", "operator": "equals", "value": "1"}, {"id": "2", "operator": "equals", "value": "0"}], "other": True}, ("other", "2")),
          "sort": ({"order": [{"field": "id", "direction": "desc"}]}, ("main",))}


@pytest.mark.parametrize("kind", MIDDLE)
def test_each_item_in_a_loop_reads_what_the_run_gave_it(world, kind):
    """The records joined the batches and their items were paired by their numbers: behind an IF, a Switch or a Sort the preview showed another
    item's data, without a word (found before 1.3.2). Every item, every way it reads the others, as the run had it."""
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    asks = {"index": "{{ index }} of {{ items | length }}", "origin": "{{ origin['Rows'].id }}", "middle": "{{ steps['Middle'] | length }} from {{ steps['Middle'][0].id }}",
            "each": "{{ steps['Each'] | map(attribute='id') | list }}", "lone": "{{ origin['Lone'].id }}"}
    params, outputs = MIDDLE[kind]
    say = [node(f"{name}{at}", "set", f"{name}{at}", fields(("said", text)), 600, 100 * at, settings={"on_error": "error_output"}) for at in range(len(outputs) + 2) for name, text in asks.items()]
    # behind each output, behind two of them at once, and beside the step
    into = [edge("i", f"{name}{at}", output) for at, output in enumerate(outputs) for name in asks] + [edge("i", f"{name}{len(outputs)}", output) for output in outputs for name in asks]
    into += [edge("e", f"{name}{len(outputs) + 1}", "batch") for name in asks]
    middle = {**node("i", kind, "Middle", params, 400), "type_version": 3 if kind == "switch" else 1}
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "set", "List", fields(("all", ODD)), 100), node("p", "splitOut", "Rows", {"field": "all"}, 200), node("e", "loop", "Each", {"batch_size": 3}, 300),
                       node("o", "filter", "Lone", {"conditions": [{"left": "{{ json.id }}", "operator": "equals", "right": "5"}]}, 400, 300), middle, *say],
                      [edge("m", "l"), edge("l", "p"), edge("p", "e"), edge("e", "o", "batch"), edge("e", "i", "batch"), *into, {**edge("index0", "e"), "input": "back"}])
    run_id = _run_of(client, people, where, flow)
    for one in say:
        with client.app.state.database.session() as db:
            step = db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == run_id, ExecutionStep.node_id == one["id"]))
            ran, count = [str(item["json"]["said"]).replace("'", '"') for item in step.outputs["main"]], step.input_count
        answers = [several(client, where, [asks[one["name"][:-1]]], run_id, one["id"], item=at).json()["results"][0] for at in range(count)]
        said = [str(answer["result"]) for answer in answers if answer["error"] is None]
        assert said == ran and not any(answer.get("untold") for answer in answers), (one["name"], ran, answers)


def test_a_step_is_taken_for_named_where_it_is_and_nowhere_else(world):
    """A step of the loop called Set hid the numbers of a condition that reads "Settings", outside of it."""
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    flow = definition([node("m", "manualTrigger", "Start"), node("t", "set", 'Settings "A"', fields(("least", "4")), 50), node("l", "set", "List", fields(("all", ODD)), 100), node("p", "splitOut", "Rows", {"field": "all"}, 200),
                       node("e", "loop", "Each", {"batch_size": 5}, 300), node("g", "loop", "Inner", {"batch_size": 2}, 350), node("s", "set", "Set", None, 400), node("i", "if", "ge", {"conditions": [], "combine": "all"}, 500)],
                      [edge("m", "t"), edge("t", "l"), edge("l", "p"), edge("p", "e"), edge("e", "g", "batch"), edge("g", "s", "batch"), edge("s", "i"), {**edge("i", "g", "true"), "input": "back"}, {**edge("g", "e", "done"), "input": "back"}])
    run_id = _run_of(client, people, where, flow)
    def told(right):
        return several(client, where, [], run_id, "i", conditions=[{"left": "{{ json.id }}", "operator": "greater", "right": right}]).json()["counted"]["met"]
    for known in ('{{ steps["Settings \\"A\\""][0].least }}', """{{ steps['Settings "A"'][0].least }}""", '{{ steps["List"][0].least or 4 }}', "{{ 4 if 'steps[\"Set\"]' else steps.List[0].least }}", '{{ origin["Rows"].id - 1 + json.steps | default(0) }}'):
        assert told(known) is not None, known
    for unknown in ('{{ steps["Set"][0].id }}', "{{ steps . Set[0].id }}", '{{ steps[ "Se" ~ "t" ][0].id }}', "{{ steps | length }}", '{{ (steps)["Set"][0].id }}', '{{ steps["Nobody"] | length }}', "{{ index }}"):
        assert told(unknown) is None, unknown


@pytest.mark.parametrize("end", ("", "\\", "\\\n", "'"), ids=("open", "a sign that escapes nothing", "a line that ends so", "the other quote"))
def test_a_text_nobody_closed_is_read_once(world, end):
    """From each of its quotes it was read to the end again: one question held the whole server for ten seconds (security review before 1.3.2)."""
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    for quote in "\"'":
        written = "{{ " + ("\\" + quote) * 19_000 + end + " }}"
        began = time.monotonic()
        for run, more in ((run_id, {"conditions": [{"left": written, "operator": "equals", "right": "x"}]}), (None, {})):
            assert several(client, ids["Invoices"], [written] if run is None else [], run, **more).status_code == 200
        assert time.monotonic() - began < 2 * slower()


def test_of_several_conditions_those_that_can_be_told_are_counted(world):
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    now = {"into": [["i", "true"]], "names": {"e": "Each", "p": "Rows", "i": "i", "new": "New"}}  # a step added into the loop since
    run_id = _run_of(client, people, where, _sorted_flow({"i": ("if", {"conditions": [], "combine": "all"})}, batch=3))
    with client.app.state.database.session() as db:
        db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == run_id, ExecutionStep.node_id == "i")).made_of = None  # as 1.3.1 kept it
    rows = [{"left": "{{ index }}", "operator": "equals", "right": "0"}, {"left": "{{ json.items | default(json.id) }}", "operator": "less", "right": "4"}]  # a field called items is of the item
    told = several(client, where, [], run_id, "new", now=now, conditions=rows).json()
    assert [(one["met"], one["failed"]) for one in told["conditions"]] == [(None, None), (3, 0)] and told["counted"] == {"of": 8, "all": 8, "met": None, "failed": None}
    cases = {"cases": [{"id": "1", "operator": "equals", "value": "{{ index }}"}], "other": True}
    sent = several(client, where, [], run_id, "new", now=now, switch={"value": "{{ json.id }}", **cases}).json()
    assert sent["routes"] == {} and sent["counted"] is None


def test_what_a_record_kept_a_part_of_is_not_counted_as_the_whole(world):
    """Of 40 items it kept 21: `items | length` greater than 30 was said of none, and `origin` could be worked out for none; a run has them all."""
    from flowyard import instance_settings

    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    with client.app.state.database.session() as db:
        instance_settings.set(db, "runs.data_store_kb", "64")
    asks = {"items": ("{{ items | length }}", "greater", "30"), "steps": ('{{ steps["Start"] | length }}', "greater", "30"), "index": ("{{ index }}", "less", "10"), "origin": ('{{ origin["Start"].k }}', "less", "10")}
    rows = {name: dict(zip(("left", "operator", "right"), one, strict=True)) for name, one in asks.items()}
    flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Same", fields(("x", "1")), 200), *(node(name, "if", name, {"conditions": [row], "combine": "all"}, 400) for name, row in rows.items())],
                      [edge("m", "s"), *(edge("s", name) for name in rows)])
    with client.app.state.database.session() as db:
        run_id = records.create(db, workflow=db.get(Workflow, where), environment="uat", trigger_type="manualTrigger", start_node_id="m", definition=flow, version_number=None, triggered_by=people["mia"].id,
                                start_items=[{"json": {"k": k, "t": "x" * 3000}} for k in range(40)]).id
    from tests.test_run_to_a_step import run_now
    assert run_now(client, run_id)[0] == "success"
    told = {name: several(client, where, ["{{ origin['Start'].k }}"], run_id, name, item=3, conditions=[row]).json() for name, row in rows.items()}
    kept = told["index"]["items"]
    assert 10 < kept < 40 and [_gave(client, run_id, name).get("true") for name in rows] == [40, 40, 10, 10]
    assert {name: one["counted"]["met"] for name, one in told.items()} == {"items": None, "steps": None, "index": 10, "origin": 10}
    assert all(one["counted"]["of"] == kept and one["counted"]["all"] == 40 and one["results"][0]["result"] == "3" for one in told.values())


def test_of_a_loop_s_items_that_were_kept_the_batch_is_known(world):
    """The loop's own record kept 4 of its 8 items, the step behind it 6: those of the first batch read it still."""
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    run_id = _run_of(client, people, where, _sorted_flow({"i": ("if", {"conditions": [], "combine": "all"})}, batch=3))
    with client.app.state.database.session() as db:
        for step in db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run_id, ExecutionStep.node_id.in_(("e", "i")))):
            kept = 4 if step.node_id == "e" else 6
            step.input, step.outputs = step.input[:kept], {name: items[:kept] for name, items in step.outputs.items()}
    asked = ["{{ index }}", "{{ items | map(attribute='id') | list }}", "{{ steps['Each'] | map(attribute='id') | list }}"]
    said = [[one["result"] for one in several(client, where, asked, run_id, "i", item=at).json()["results"]] for at in (1, 3)]
    assert said == [["1", "[1, 2, 3]", "[1, 2, 3]"], ["0", "[4]", "[4]"]]
    rows = [{"left": "{{ index }}", "operator": "equals", "right": "0"}, {"left": "{{ json.id }}", "operator": "less", "right": "4"}]
    assert [one["met"] for one in several(client, where, [], run_id, "i", conditions=rows).json()["conditions"]] == [None, 3]


def test_what_the_records_do_not_say_is_no_mistake_of_the_expression(world):
    """In a loop a run knows which order an item came of, the records of an older version do not. The preview said a step puts them together,
    advised the first one, and a field clicked there was written as the first one's, for every item."""
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    asks, into = _asking("f", "main", ["own", "origin"])
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "set", "List", fields(("all", ODD)), 100), node("p", "splitOut", "Rows", {"field": "all"}, 200), node("e", "loop", "Each", {"batch_size": 3}, 300),
                       node("f", "filter", "Some", {"conditions": [{"left": "{{ json.id }}", "operator": "greater", "right": "1"}]}, 400), node("a", "aggregate", "Together", {"mode": "items", "name": "rows"}, 800), *asks],
                      [edge("m", "l"), edge("l", "p"), edge("p", "e"), edge("e", "f", "batch"), *into, {**edge("own", "e", "true"), "input": "back"}, edge("e", "a", "done")])
    run_id = _run_of(client, people, where, flow)
    assert _gave(client, run_id, "origin") == {"true": 5, "false": 2}  # the run knew them all
    assert preview(client, where, "{{ origin['Rows'].id }}", run_id, "origin").json()["result"] == "2"
    with client.app.state.database.session() as db:
        for step in db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run_id, ExecutionStep.times > 1, ExecutionStep.node_id != "e")):
            step.made_of = None  # as 1.3.1 kept it
    said = preview(client, where, "{{ origin['Rows'].id }}", run_id, "origin").json()
    assert said["untold"] is True and "kept" in said["error"] and "puts items together" not in said["error"]
    now = {"into": [["a", "main"]], "names": {"a": "Together", "p": "Rows", "new": "New"}}
    together = preview(client, where, "{{ origin['Rows'].id }}", run_id, "new", now=now).json()
    assert "untold" not in together and "puts items together" in together["error"]


def test_what_a_step_gave_stays_as_it_is_when_the_one_before_it_was_pinned_since(world):
    """The pin is of another number of items than the run had: only what those before it were made of is not known."""
    client, people, ids, _run_id = world
    where = ids["Invoices"]
    sign_in(client, people["mia"])
    run_id = _run_of(client, people, where, _sorted_flow({"i": ("if", {"conditions": [], "combine": "all"})}, batch=3))
    assert client.put(f"/api/v1/workflows/{where}/pins/p", json={"outputs": {"main": [{"json": {"id": 70}}, {"json": {"id": 80}}]}}, headers=API).status_code == 200
    now = {"into": [["e", "batch"]], "names": {"e": "Each", "p": "Rows", "i": "i"}}
    said = several(client, where, ["{{ origin['Each'].id }}", "{{ steps['Each'][index].id }}", "{{ origin['Rows'].id }}"], run_id, "i", now=now, item=4).json()["results"]
    assert [one["result"] for one in said] == ["5", "5", None] and said[2]["untold"] is True


def test_a_condition_too_much_for_the_server_says_so_alone(world, monkeypatch):
    """The comparison itself ran out of the budget, or of Python's depth: the whole answer was a 500 (found while the plan was simplified)."""
    from flowyard.engine import limits

    client, people, ids, _run_id = world
    monkeypatch.setattr(limits, "MAX_EVALUATION_SIZE", 3_000_000)
    sign_in(client, people["mia"])
    deep = "x"
    for _ in range(600):
        deep = {"a": deep}
    pin = {"outputs": {"main": [{"json": {"rows": list(range(100_000)), "deep": deep, "n": 1}}]}}
    assert client.put(f"/api/v1/workflows/{ids['Invoices']}/pins/m", json=pin, headers=API).status_code == 200
    now = {"into": [["m", "main"]], "names": {"m": "Order", "new": "New"}}
    fine = {"left": "{{ json.n }}", "operator": "equals", "right": "1"}
    for hard, count in (({"left": "{{ json.rows }}", "operator": "matches", "right": "x"}, 10), ({"left": "{{ json.deep }}", "operator": "equals", "right": "{{ json.deep }}"}, 1)):
        told = several(client, ids["Invoices"], [], None, "new", now=now, conditions=[fine, *[hard] * count]).json()["conditions"]
        assert told[0]["holds"] is True and told[-1]["holds"] is None and told[-1]["error"], (hard, told[-1])


def test_patterns_of_many_conditions_take_no_longer_than_one_evaluation(world, monkeypatch):
    """Each may take a second of its own: sixty of them held the server for a minute."""
    from flowyard.engine import limits

    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    monkeypatch.setattr(limits, "PATTERNS_SECONDS", 0.5)
    slow = {"left": "a" * 40 + "b", "operator": "matches", "right": "(a|aa)+$"}
    began = time.monotonic()
    told = several(client, ids["Invoices"], [], run_id, conditions=[slow] * 12).json()["conditions"]
    assert time.monotonic() - began < 4 * slower() and all(one["holds"] is None and one["error"] for one in told)


def test_a_value_is_shown_as_it_is_compared_and_written(world):
    """10.0 is 10 in a text, and does not contain a dot; a number no text can hold took the answers of all with it (review of plan 92)."""
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    flow = ids["Invoices"]
    answer = several(client, flow, ["{{ json.a * 5.0 }}", "{{ json.a / 4 }}", "{{ 10 ** 5000 }}", "{{ [10 ** 5000] }}", "{{ json.a }}"], run_id, conditions=[
        {"left": "{{ json.a * 5.0 }}", "operator": "contains", "right": "."}, {"left": "{{ 10 ** 5000 }}", "operator": "equals", "right": "1"}]).json()
    assert [one["result"] for one in answer["results"]] == ["10", "0.5", None, None, "2"]
    assert [one["error"] for one in answer["results"]] == [None, None, "The number is too large.", "The number is too large.", None]
    assert answer["conditions"][0]["left"]["result"] == "10" and answer["conditions"][0]["holds"] is False and answer["conditions"][1]["error"] == "The number is too large."
    assert preview(client, flow, "{{ 10 ** 5000 }}", run_id).json()["error"] == "The number is too large."


def test_large_data_many_times_take_no_longer_than_one_evaluation(world, monkeypatch):
    """Sixty rows over sixteen megabytes held the server for half a minute (review of plan 92): of a value only what is shown is written,
    a long text is no number, and the clock is looked at before each."""
    from flowyard.engine import limits

    client, people, ids, _run_id = world
    sign_in(client, people["mia"])
    pin = {"outputs": {"main": [{"json": {"digits": "9" * 400_000, "rows": [{"id": number, "name": "x" * 20} for number in range(12_000)]}}]}}
    assert client.put(f"/api/v1/workflows/{ids['Invoices']}/pins/m", json=pin, headers=API).status_code == 200
    now = {"into": [["m", "main"]], "names": {"m": "Order", "new": "New"}}
    several(client, ids["Invoices"], [], None, "new", now=now, conditions=[])
    began = time.thread_time()
    asked = {"conditions": [{"left": "{{ json.digits }}", "operator": "greater", "right": "5"}] * 60, "values": ["{{ json.rows }}"] * 60}
    from flowyard.runs import preview as previews
    context = {"json": pin["outputs"]["main"][0]["json"]}
    told = [previews._compared(row, context) for row in asked["conditions"]]
    shown = [previews._gives(value, context) for value in asked["values"]]
    assert time.thread_time() - began < 3 * slower() and all(one["holds"] is not None for one in told) and shown[-1]["result"].endswith("…")
    monkeypatch.setattr(limits, "EVALUATION_SECONDS", 0.0)
    late = several(client, ids["Invoices"], ["{{ json.rows }}"], None, "new", now=now, conditions=asked["conditions"][:2]).json()
    assert "takes longer" in late["results"][0]["error"] and all("takes longer" in one["error"] for one in late["conditions"])


def test_several_values_share_the_budget_of_one(world, monkeypatch):
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    large = "{{ ('x' * 999999) | wrap('y') }}"
    results = several(client, ids["Invoices"], [large] * 60, run_id).json()["results"]
    assert results[0]["error"] is None and "too much data" in results[-1]["error"] and all(len(one["result"] or "") < 3000 for one in results)


def test_the_mark_of_a_secret_is_not_shown(world):
    """What stands for it here is shown as a secret is anywhere."""
    from flowyard.engine.expressions import SECRET_MARK

    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    assert preview(client, ids["Invoices"], "Bearer {{ secret }}", run_id).json()["result"] == "Bearer ••••"
    answer = several(client, ids["Invoices"], ["{{ secret }}", "{{ [secret] }}", "{{ json[secret] | plus(1) }}", "{{ secret | cut(0, 9) }}"], run_id)
    assert SECRET_MARK not in answer.text and [one["result"] for one in answer.json()["results"]][:2] == ["••••", '["••••"]']
