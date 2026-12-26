# SPDX-License-Identifier: AGPL-3.0-or-later
"""A failed production run runs the Action on failure of the start step that began it (spec
2026-11-28-flowyard-action-on-failure-design.md; plan 17, Task 7; before: Workflow on error, design of
runs B3): a step On error of its own flow or another workflow, with what failed; read from the run's
own definition; never for UAT, never a chain, never when the one who chose a workflow may no longer
run it or it lost its step On error."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from flowyard import workflow_versions, workflows
from flowyard.models import Execution, User, Workflow, utcnow
from flowyard.runs import failures, queue, records
from tests._engine import definition, edge, fields, node
from tests._world import build, set_role

ON_ERROR = definition([node("e", "errorTrigger", "On error"), node("s", "set", "Say", fields(("said", "yes")), 200)],
                      [edge("e", "s")])


def flow(action=None):
    """Start (By hand) → Divide, which fails; a step On error "oops" → Tell; the start step's action."""
    start = node("m", "manualTrigger", "Start", settings={"on_failure": action} if action else None)
    return definition([start, node("d", "set", "Divide", fields(("x", "{{ 1 / 0 }}")), 200),
                       node("oops", "errorTrigger", "Oops", None, 0, 200),
                       node("t", "set", "Tell", fields(("said", "no")), 200, 200)],
                      [edge("m", "d"), edge("oops", "t")])


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    database = client.app.state.database
    with database.session() as db:
        ids["Handler"] = workflows.create(db, people["mia"], name="Handler", project_id=ids["finance"]).id
    for workflow_id, content in ((ids["Invoices"], flow()), (ids["Handler"], ON_ERROR)):
        with database.session() as db:
            workflow_versions.save(db, people["mia"], workflow_id, target="production", base_version=1, definition=content)
    return client, people, ids


def to_handler(people, ids):
    return {"run": "workflow", "workflow": ids["Handler"], "set_by": people["mia"].id}


def failed_run(client, ids, content, environment="production", trigger="manualTrigger", start="m"):
    with client.app.state.database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment=environment,
                             trigger_type=trigger, start_node_id=start, definition=content, version_number=2,
                             triggered_by=None)
        run.status, run.started_at, run.worker_id = "running", utcnow(), "w"
        db.flush()
        assert queue.finish_owned(db, run.id, "w", status="error", now=utcnow(), error_node_id="d",
                                  error_message="The run took longer than {minutes} minutes.", error_values={"minutes": 3})
        return run.id


def fired(client, run_id):
    with client.app.state.database.session() as db:
        return failures.start_failure_action(db, db.get(Execution, run_id), public_origin="https://flow.example")


def started_run(client, run_id):
    with client.app.state.database.session() as db:
        run = db.get(Execution, run_id)
        return run, run.start_items[0]["json"], run.definition


def test_a_failed_production_run_starts_the_step_on_error_of_its_own_workflow(world):
    client, people, ids = world
    content = flow({"run": "step", "node": "oops"})
    run_id = failed_run(client, ids, content)
    run, item, ran = started_run(client, fired(client, run_id))
    assert (run.workflow_id, run.environment, run.trigger_type, run.start_node_id, run.version_number,
            run.error_of_execution_id) == (ids["Invoices"], "production", "errorTrigger", "oops", 2, run_id)
    assert ran == content  # the version that failed, not the newest
    assert item["workflow"] == {"id": ids["Invoices"], "name": "Invoices"}
    assert item["execution"]["id"] == run_id and item["execution"]["error"] == "The run took longer than 3 minutes."
    assert item["execution"]["url"] == f"https://flow.example/workflows/{ids['Invoices']}/runs/{run_id}"
    assert (item["execution"]["environment"], item["execution"]["error_step"]) == ("production", "Divide")


def test_a_failed_production_run_starts_another_workflow(world):
    client, people, ids = world
    run_id = failed_run(client, ids, flow(to_handler(people, ids)))
    run, item, _ = started_run(client, fired(client, run_id))
    assert (run.workflow_id, run.environment, run.trigger_type, run.start_node_id, run.error_of_execution_id) == \
        (ids["Handler"], "production", "errorTrigger", "e", run_id)
    assert item["workflow"] == {"id": ids["Invoices"], "name": "Invoices"} and item["execution"]["error_step"] == "Divide"


def test_only_production_and_never_a_chain(world):
    client, people, ids = world
    for content in (flow({"run": "step", "node": "oops"}), flow(to_handler(people, ids))):
        assert fired(client, failed_run(client, ids, content, environment="uat")) is None
        assert fired(client, failed_run(client, ids, content, trigger="errorTrigger", start="oops")) is None
    assert fired(client, failed_run(client, ids, flow())) is None  # no action


def test_the_action_of_the_version_that_ran(world):
    """Review Focus 9: a newer production version with another action changes no run that failed."""
    client, people, ids = world
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="production", base_version=2,
                               definition=flow({"run": "step", "node": "oops"}))
    assert fired(client, failed_run(client, ids, flow())) is None
    run, _, _ = started_run(client, fired(client, failed_run(client, ids, flow(to_handler(people, ids)))))
    assert run.workflow_id == ids["Handler"]


def test_no_run_when_the_choice_no_longer_holds(world, caplog):
    """Rights taken away, the step gone, the workflow in the trash; the log says why (review of plan 17, I-3). A
    chooser turned off still counts, as a version's author does (plan 82: the action went dead with the account)."""
    client, people, ids = world
    database = client.app.state.database
    content = flow(to_handler(people, ids))
    set_role(database, ids["finance"], people["mia"], "viewer")
    with caplog.at_level("WARNING", logger="flowyard.runs"):
        assert fired(client, failed_run(client, ids, content)) is None
    assert "its action on failure did not start: Who chose the workflow for errors may no longer run it." in caplog.text
    set_role(database, ids["finance"], people["mia"], "owner")
    with database.session() as db:
        db.get(User, people["mia"].id).disabled = True
    assert fired(client, failed_run(client, ids, content)) is not None  # turned off: as it was set up (plan 82)
    with database.session() as db:
        db.get(User, people["mia"].id).disabled = False
    with database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Handler"], target="production", base_version=2,
                               definition=definition([node("m", "manualTrigger", "Start")], []))  # no step On error
    assert fired(client, failed_run(client, ids, content)) is None
    with database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Handler"], target="production", base_version=3, definition=ON_ERROR)
    assert fired(client, failed_run(client, ids, content)) is not None
    with database.session() as db:
        workflows.delete(db, people["mia"], ids["Handler"])
    assert fired(client, failed_run(client, ids, content)) is None
    with database.session() as db:
        # twice: with its chooser turned off (plan 82), and with all in place
        assert db.scalar(select(func.count()).select_from(Execution).where(Execution.workflow_id == ids["Handler"])) == 2
    broken = flow({"run": "step", "node": "t"})  # not a step On error (a save refuses it; a run never starts one)
    assert fired(client, failed_run(client, ids, broken)) is None


def running_production_run(client, ids, content, *, lease_until=None):
    with client.app.state.database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="production",
                             trigger_type="manualTrigger", start_node_id="m", definition=content, version_number=2,
                             triggered_by=None)
        run.status, run.started_at, run.worker_id, run.lease_until = "running", utcnow(), "w-old", lease_until
        return run.id


def action_runs(client, run_id):
    with client.app.state.database.session() as db:
        return db.scalars(select(Execution.id).where(Execution.error_of_execution_id == run_id)).all()


def test_a_run_that_broke_or_was_interrupted_runs_its_action(world, monkeypatch):
    """Review of plan 13, M2: a production run that ends as an error outside the walk (it broke on a
    bug, or a restart interrupted it) runs its action too."""
    from flowyard.runs import workers

    client, people, ids = world
    content = flow({"run": "step", "node": "oops"})
    pool = workers.Workers(client.app.state.database, client.app.state.settings, client.app.state.files, count=0)
    interrupted = running_production_run(client, ids, content, lease_until=utcnow() - timedelta(minutes=5))
    pool._recover()
    assert len(action_runs(client, interrupted)) == 1
    broke = running_production_run(client, ids, content, lease_until=utcnow() + timedelta(minutes=5))

    def breaks(execution_id, stop):
        raise RuntimeError("a bug")

    monkeypatch.setattr(pool, "_walk", breaks)
    pool._execute(broke, "w-old")
    assert len(action_runs(client, broke)) == 1


def test_the_choices_of_workflows_on_failure_cost_the_same_for_more_workflows(world):
    """Review of plan 13, M4: a few queries, not some for each workflow."""
    from sqlalchemy import event

    client, people, ids = world
    database = client.app.state.database

    def counted():
        seen = []
        listener = lambda *args: seen.append(1)  # noqa: E731
        event.listen(database.engine, "before_cursor_execute", listener)
        try:
            with database.session() as db:
                choices = workflows.failure_workflow_choices(db, people["mia"], db.get(Workflow, ids["Invoices"]))
        finally:
            event.remove(database.engine, "before_cursor_execute", listener)
        return len(seen), choices

    before, choices = counted()
    assert (ids["Handler"], "Handler") in choices
    for number in range(8):
        with database.session() as db:
            more = workflows.create(db, people["mia"], name=f"More {number}", project_id=ids["finance"]).id
            workflow_versions.save(db, people["mia"], more, target="production", base_version=1, definition=ON_ERROR)
    after, choices = counted()
    assert len(choices) == 9 and after == before
