# SPDX-License-Identifier: AGPL-3.0-or-later
"""The switches of a workflow's environments (design of runs, B4; plan 13, Task 1): UAT on,
Production on (only with a version), Schedule in UAT; an editor and up; and a workflow moved to the
trash cancels its queued runs."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from flowyard import workflow_versions, workflows
from flowyard.models import AuditEvent, Execution, Workflow
from flowyard.projects import Invalid
from flowyard.roles import Forbidden
from flowyard.runs import records
from tests._engine import definition, edge, fields, node
from tests._world import API, build, set_role, sign_in
from tests.conftest import form_token

FLOW = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("x", "1")), 200)],
                  [edge("m", "s")])


@pytest.fixture
def world(client):
    return build(client.app.state.database)


def _workflow(database, workflow_id):
    with database.session() as db:
        return db.get(Workflow, workflow_id)


def test_an_editor_switches_uat_and_production_and_it_is_recorded(client, world):
    people, ids = world
    database = client.app.state.database
    with database.session() as db:
        workflows.switch(db, people["mia"], ids["Invoices"], uat=True)
    found = _workflow(database, ids["Invoices"])
    assert (found.uat_active, found.production_active) == (True, False)
    assert not hasattr(found, "uat_schedule_enabled")  # Run in UAT too is a switch of the step now (plan 28b)
    with database.session() as db, pytest.raises(Invalid) as refused:
        workflows.switch(db, people["mia"], ids["Invoices"], production=True)
    assert refused.value.problems[0].message == workflows.PRODUCTION_FIRST
    with database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="production", base_version=1,
                               definition=FLOW)
    with database.session() as db:
        workflows.switch(db, people["mia"], ids["Invoices"], production=True, uat=False)
    found = _workflow(database, ids["Invoices"])
    assert (found.uat_active, found.production_active) == (False, True)
    with database.session() as db:
        details = db.scalars(select(AuditEvent.details).where(AuditEvent.action == "workflow.environment_switched")
                             .order_by(AuditEvent.id)).all()
    assert details == [{"uat": True}, {"production": True, "uat": False}]


def test_a_runner_may_not_switch(client, world):
    people, ids = world
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    with client.app.state.database.session() as db, pytest.raises(Forbidden):
        workflows.switch(db, people["otto"], ids["Invoices"], uat=True)


def test_the_page_switches_without_javascript_and_the_api_too(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    page = client.get(f"/workflows/{ids['Invoices']}").text
    assert f'action="/workflows/{ids["Invoices"]}/switches"' in page
    answer = client.post(f"/workflows/{ids['Invoices']}/switches",
                         data={"csrf_token": form_token(client, f"/workflows/{ids['Invoices']}"), "uat": "on"})
    assert answer.status_code == 303 and "saved=switches_saved" in answer.headers["location"]
    assert _workflow(client.app.state.database, ids["Invoices"]).uat_active is True
    answer = client.patch(f"/api/v1/workflows/{ids['Invoices']}/switches", json={"uat": False}, headers=API)
    assert answer.status_code == 200 and answer.json()["switches"] == {"uat": False, "production": False}
    assert 'name="uat_schedule"' not in client.get(f"/workflows/{ids['Invoices']}").text  # at the step (plan 28b)
    set_role(client.app.state.database, ids["finance"], people["mia"], "viewer")
    assert f'action="/workflows/{ids["Invoices"]}/switches"' not in client.get(f"/workflows/{ids['Invoices']}").text


def test_a_workflow_moved_to_the_trash_cancels_its_queued_runs(client, world):
    people, ids = world
    database = client.app.state.database
    with database.session() as db:
        workflow = db.get(Workflow, ids["Invoices"])
        queued = records.create(db, workflow=workflow, environment="uat", trigger_type="manualTrigger",
                                start_node_id="m", definition=FLOW, version_number=None, triggered_by=None).id
        running = records.create(db, workflow=workflow, environment="uat", trigger_type="manualTrigger",
                                 start_node_id="m", definition=FLOW, version_number=None, triggered_by=None)
        running.status = "running"
        running = running.id
    with database.session() as db:
        workflows.delete(db, people["mia"], ids["Invoices"])
    with database.session() as db:
        assert (db.get(Execution, queued).status, db.get(Execution, running).status) == ("canceled", "running")
