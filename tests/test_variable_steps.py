# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps Read variables and Write variable (plan 36, Task 7; spec 2026-12-04 chat starts and variables, B): the
value of the run's environment; a UAT run never changes production's; a missing variable made with its origin."""
from __future__ import annotations

import pytest

from flowyard import variables
from flowyard.engine import walk
from flowyard.models import Workflow
from flowyard.projects import Invalid
from tests._engine import context, definition, edge, node
from tests._world import build


@pytest.fixture
def world(database):
    people, ids = build(database)
    with database.session() as db:
        variables.create(db, db.merge(people["mia"]), ids["finance"], name="limit", type="number", production="100",
                         uat="5", uat_same=False, comment="")
        variables.create(db, db.merge(people["mia"]), ids["finance"], name="region", type="text", production="eu",
                         uat=None, uat_same=True, comment="")
    return database, people, ids


def _variables(database, workflow_id, environment, author_id):
    """The worker's callable, over the test's database."""
    from flowyard.engine import StepFailed

    def work(action, given):
        with database.session() as db:
            workflow = db.get(Workflow, workflow_id)
            if action == "read":
                return variables.read(db, workflow.project_id, given, environment)
            try:
                return variables.write(db, workflow, given["name"], given["value"], given["type"], environment,
                                       author_id=author_id)
            except Invalid as refused:
                raise StepFailed(refused.problems[0].message) from None

    return work


def _run(database, ids, people, steps, environment="uat"):
    flow = definition([node("m", "manualTrigger", "Start"), *steps],
                      [edge("m", steps[0]["id"])] + [edge(one["id"], two["id"]) for one, two in zip(steps, steps[1:])])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"amount": 7}}],
                       context=context(environment=environment,
                                       variables=_variables(database, ids["Invoices"], environment, people["mia"].id)),
                       on_step=records.append)
    return outcome, records


def test_read_adds_the_values_of_the_run_s_environment(world):
    database, people, ids = world
    _outcome, records = _run(database, ids, people, [node("r", "readVariables", "Read", {"names": ["limit"]}, 200)])
    assert records[-1].outputs["main"][0]["json"] == {"amount": 7, "vars": {"limit": 5}}
    _outcome, records = _run(database, ids, people, [node("r", "readVariables", "Read", {}, 200)], "production")
    assert records[-1].outputs["main"][0]["json"]["vars"] == {"limit": 100, "region": "eu"}


def test_a_uat_run_writes_only_uat(world):
    database, people, ids = world
    _outcome, records = _run(database, ids, people, [
        node("w", "writeVariable", "Write as", {"name": "region", "value": "{{ json.amount }}x", "type": "text"}, 200)])
    assert records[-1].outputs["main"][0]["json"]["variable"] == {"name": "region", "value": "7x"}
    with database.session() as db:
        assert variables.read(db, ids["finance"], ["region"], "production") == {"region": "eu"}
        assert variables.read(db, ids["finance"], ["region"], "uat") == {"region": "7x"}


def test_write_makes_a_missing_variable_with_its_origin(world):
    database, people, ids = world
    _run(database, ids, people, [node("w", "writeVariable", "Write as", {"name": "seen", "value": "3", "type": "number"},
                                      200)], "production")
    with database.session() as db:
        (made,) = [one for one in variables.list(db, db.merge(people["mia"]), ids["finance"]) if one.name == "seen"]
        assert made.production == 3 and made.comment == "Made by the workflow Invoices."
        assert made.created_by_workflow_name == "Invoices"


def test_a_value_not_of_its_type_fails_the_step(world):
    database, people, ids = world
    outcome, _records = _run(database, ids, people, [
        node("w", "writeVariable", "Write as", {"name": "limit", "value": "lots", "type": "number"}, 200)])
    assert outcome.status == "error" and outcome.error_message == variables.NOT_A_NUMBER


def test_the_definitions_check_names():
    from flowyard import definitions

    def problems(params):
        flow = definition([node("m", "manualTrigger", "Start"), node("r", "readVariables", "Read", params, 200)],
                          [edge("m", "r")])
        return [problem.message for problem in definitions.check(flow, full=True)[0]]

    assert problems({"names": ["limit", "region"]}) == []
    assert problems({"names": ["no spaces please"]}) and problems({"names": "limit"})


def test_the_editor_lists_the_project_s_variables(client):
    from tests._world import sign_in

    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        variables.create(db, db.merge(people["mia"]), ids["finance"], name="limit", type="number", production="1",
                         uat=None, uat_same=True, comment="")
    sign_in(client, people["mia"])
    found = client.get(f"/api/v1/workflows/{ids['Invoices']}/variables", headers={"X-Flowyard": "1"}).json()
    assert found == {"choices": [{"name": "limit", "type": "number"}]}


def test_a_run_of_the_worker_reads_and_writes(database, settings, tmp_path):
    from flowyard.files import DiskFileStore
    from flowyard.runs import records, workers
    from tests.test_run_queue import wait_for

    people, ids = build(database)
    flow = definition([node("m", "manualTrigger", "Start"),
                       node("w", "writeVariable", "Write as", {"name": "count", "value": "2", "type": "number"}, 200),
                       node("r", "readVariables", "Read", {"names": ["count"]}, 400)], [edge("m", "w"), edge("w", "r")])
    with database.session() as db:
        run_id = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat",
                                trigger_type="manualTrigger", start_node_id="m", definition=flow, version_number=None,
                                triggered_by=people["mia"].id).id
    pool = workers.Workers(database, settings, DiskFileStore(tmp_path / "files"), count=1, poll=0.05)
    pool.start()
    try:
        assert wait_for(database, run_id, "success", "error").status == "success"
    finally:
        pool.stop(grace=5)
    with database.session() as db:
        assert variables.read(db, ids["finance"], ["count"], "uat") == {"count": 2}
