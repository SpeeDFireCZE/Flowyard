# SPDX-License-Identifier: AGPL-3.0-or-later
"""The preview of an expression (spec 2026-11-29-flowyard-regex-and-step-data-design.md; plan 18,
Task 9): what `{{ }}` gives for the first item of a step's input in a run, with the outputs of the
steps that ran before it, as the run recorded them; for one who reads the workflow, and only for a
run of that workflow."""
from __future__ import annotations

import json

import pytest

from flowyard.models import Workflow, utcnow
from flowyard.runs import records
from tests._engine import definition, edge, fields, node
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
    assert "does not come from one item of “In”" in shown('{{ origin["In"].x }}', "b") and shown('{{ origin["In"].x }}', "new", now={"into": [["i", "main"]], "names": names}) == "1"
    renamed = {"into": [["e", "done"]], "names": names | {"i": "Renamed"}}  # in the editor, since the run
    assert "does not come from one item of “Renamed”" in shown('{{ origin["Renamed"].x }}', "b", now=renamed)
    assert "gave nothing before this step" in shown('{{ origin["Nobody"].x }}', "n")
    pin = {"outputs": {"main": [{"json": {"n": 9}}]}}  # as many as came: each of the one with its number
    assert client.put(f"/api/v1/workflows/{where}/pins/n", json=pin, headers=API).status_code == 200
    assert shown('{{ json.n }} {{ origin["People"].name }}', "new", now={"into": [["n", "main"]], "names": names}) == "9 Bob"
