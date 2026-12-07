# SPDX-License-Identifier: AGPL-3.0-or-later
"""The preview of an expression (spec 2026-11-29-flowyard-regex-and-step-data-design.md; plan 18,
Task 9): what `{{ }}` gives for the first item of a step's input in a run, with the outputs of the
steps that ran before it, as the run recorded them; for one who reads the workflow, and only for a
run of that workflow."""
from __future__ import annotations

import pytest

from flowyard.models import Workflow, utcnow
from flowyard.runs import records
from tests._engine import definition, node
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


def preview(client, workflow_id, expression, run_id, node_id="s"):
    return client.post(f"/api/v1/workflows/{workflow_id}/expression-preview",
                       json={"expression": expression, "run": run_id, "node": node_id}, headers=API)


def test_the_result_for_the_first_item_with_the_earlier_steps(world):
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    assert preview(client, ids["Invoices"], "{{ json.a * 3 }}", run_id).json() == {"ran": True, "result": "6", "error": None}
    assert preview(client, ids["Invoices"], "{{ steps['Start'][0].mail }}", run_id).json()["result"] == "mia@example.com"
    assert preview(client, ids["Invoices"], "{{ regex_extract(json.note, '\\\\d+') }}", run_id).json()["result"] == "12"
    assert preview(client, ids["Invoices"], "{{ items | length }}", run_id).json()["result"] == "2"
    assert preview(client, ids["Invoices"], "{{ json }}", run_id).json()["result"] == '{"a": 2, "note": "Order-12"}'


def test_an_error_a_step_that_did_not_run_and_a_long_answer(world):
    client, people, ids, run_id = world
    sign_in(client, people["mia"])
    failed = preview(client, ids["Invoices"], "{{ 1 / 0 }}", run_id).json()
    assert failed["result"] is None and "ZeroDivisionError" in failed["error"]
    assert preview(client, ids["Invoices"], "{{ json.a }}", run_id, node_id="nope").json() == \
        {"ran": False, "result": None, "error": None}
    long = preview(client, ids["Invoices"], "{{ 'x' * 3000 }}", run_id).json()["result"]
    assert len(long) == 2001 and long.endswith("…")
    assert preview(client, ids["Invoices"], "{{ " + "1 + " * 1000 + "1 }}", run_id).status_code == 422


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
