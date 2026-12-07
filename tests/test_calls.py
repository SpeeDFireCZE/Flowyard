# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run a workflow in a run on the server (spec 2026-11-29-flowyard-flow-control-design.md; plan 20,
Task 5): the called run is a run of its own workflow (its version by the environment, who may call, the
depth), with Wait at once in the calling run's worker, without it queued; files go both ways."""
from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any, ClassVar

import pytest
from sqlalchemy import select

from flowyard import nodes, workflow_versions, workflows
from flowyard.models import Execution, ExecutionStep, RunFile, Workflow, utcnow
from flowyard.nodes.base import NodeType
from flowyard.runs import service, workers
from tests._engine import definition, edge, fields, node
from tests._world import build


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def pool(client):
    return workers.Workers(client.app.state.database, client.app.state.settings, client.app.state.files, count=0)


def run_now(client, run_id, stop=None):
    """Run a queued run here, as a worker would; its outcome and its steps."""
    with client.app.state.database.session() as db:
        run = db.get(Execution, run_id)
        run.status, run.started_at, run.worker_id, run.lease_until = "running", utcnow(), "w", utcnow() + timedelta(minutes=5)
    workers_ = pool(client)
    if stop is None:
        workers_._execute(run_id, "w")
    else:
        workers_.running[run_id] = workers._Running("w", stop)
        outcome = workers_._walk(run_id, stop)
        return outcome, steps_of(client, run_id)
    with client.app.state.database.session() as db:
        return db.get(Execution, run_id).status, steps_of(client, run_id)


def steps_of(client, run_id):
    with client.app.state.database.session() as db:
        return {step.node_id: step for step in db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run_id))}


def called(client, people, ids, name, nodes_, edges, project="finance"):
    """A workflow of `project` saved to UAT with these steps; its id."""
    with client.app.state.database.session() as db:
        made = workflows.create(db, people["mia"], name=name, project_id=ids[project])
        workflow_versions.save(db, people["mia"], made.id, target="uat", base_version=1, definition=definition(nodes_, edges))
        return made.id


def doubling(client, people, ids, callers="project", name="Double", project="finance"):
    return called(client, people, ids, name, [node("c", "calledByWorkflow", "Called", {"callers": callers}),
                                              node("s", "set", "Twice", fields(("d", "{{ json.n * 2 }}")), 200)],
                  [edge("c", "s")], project=project)


def caller(target, wait=True, send="all", start=("m", "manualTrigger", "Start")):
    return definition([node(*start), node("s", "set", "Numbers", fields(("n", "{{ 3 }}")), 200),
                       node("r", "runWorkflow", "Run", {"workflow": target, "send": send, "wait": wait}, 400),
                       node("e", "noOp", "End", None, 600)],
                      [edge(start[0], "s"), edge("s", "r"), edge("r", "e")])


def start(client, person, workflow_id, content, **values):
    with client.app.state.database.session() as db:
        return service.start_by_hand(db, person, workflow_id, definition=content, **values).id


def children(client, parent):
    with client.app.state.database.session() as db:
        return list(db.scalars(select(Execution).where(Execution.parent_execution_id == parent)))


def test_a_called_workflow_runs_as_its_own_run_and_gives_its_result(world):
    client, people, ids = world
    target = doubling(client, people, ids)
    parent = start(client, people["mia"], ids["Invoices"], caller(target))
    status, steps = run_now(client, parent)
    assert status == "success" and steps["r"].outputs["main"][0]["json"]["d"] == 6
    (child,) = children(client, parent)
    assert (child.workflow_id, child.environment, child.trigger_type, child.status, child.version_number) == \
        (target, "uat", "calledByWorkflow", "success", 2)
    assert steps_of(client, child.id)["c"].outputs["main"][0]["json"]["n"] == 3


def test_each_item_in_a_run_of_its_own_and_without_waiting_queued(world):
    client, people, ids = world
    target = called(client, people, ids, "Double each", [node("c", "calledByWorkflow", "Called", {"callers": "project"}),
                                                        node("s", "set", "Twice", fields(("d", "{{ json.list * 2 }}")), 200)],
                    [edge("c", "s")])
    content = definition([node("m", "manualTrigger", "Start"), node("s", "set", "List", fields(("list", "{{ [1, 2] }}")), 200),
                          node("o", "splitOut", "Each", {"field": "list", "keep_other": False}, 400),
                          node("r", "runWorkflow", "Run", {"workflow": target, "send": "each", "wait": True}, 600)],
                         [edge("m", "s"), edge("s", "o"), edge("o", "r")])
    parent = start(client, people["mia"], ids["Invoices"], content)
    status, steps = run_now(client, parent)
    assert status == "success" and [one["json"]["d"] for one in steps["r"].outputs["main"]] == [2, 4]
    assert len(children(client, parent)) == 2
    doubled = doubling(client, people, ids)
    parent = start(client, people["mia"], ids["Invoices"], caller(doubled, wait=False))
    status, steps = run_now(client, parent)
    (child,) = children(client, parent)
    assert status == "success" and child.status == "queued" and steps["r"].outputs["main"][0]["json"] == {"n": 3}


def test_who_may_call(world):
    client, people, ids = world
    only_project = doubling(client, people, ids)
    status, steps = run_now(client, start(client, people["mia"], ids["Notes"], caller(only_project)))
    assert status == "error" and steps["r"].error["message"] == "“{name}” may be called only by workflows of its project."
    anyone = doubling(client, people, ids, callers="any", name="Double for all")
    status, _steps = run_now(client, start(client, people["mia"], ids["Notes"], caller(anyone)))
    assert status == "success"


def test_a_workflow_without_the_version_the_start_or_in_the_trash_is_not_called(world):
    client, people, ids = world
    with client.app.state.database.session() as db:  # a new workflow has a version in UAT: taken away here
        bare = workflows.create(db, people["mia"], name="Bare", project_id=ids["finance"]).id
        db.get(Workflow, bare).uat_version_id = None
    manual = called(client, people, ids, "Manual", [node("m", "manualTrigger", "Start")], [])
    gone = doubling(client, people, ids, name="Gone")
    with client.app.state.database.session() as db:
        db.get(Workflow, gone).deleted_at = utcnow()
    said = {}
    for target in (bare, manual, gone, 987654):
        _status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], caller(target)))
        said[target] = steps["r"].error["message"]
    assert said == {bare: "“{name}” has no version in UAT.", manual: "“{name}” does not start with When a workflow calls.",
                    gone: "The workflow to run is not there.", 987654: "The workflow to run is not there."}


def test_workflows_call_each_other_at_most_five_deep(world):
    client, people, ids = world
    with client.app.state.database.session() as db:
        itself = workflows.create(db, people["mia"], name="Itself", project_id=ids["finance"]).id
    content = definition([node("c", "calledByWorkflow", "Called", {"callers": "project"}),
                          node("r", "runWorkflow", "Run", {"workflow": itself, "send": "all", "wait": True}, 200)],
                         [edge("c", "r")])
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], itself, target="uat", base_version=1, definition=content)
    top = start(client, people["mia"], itself, None)
    status, _steps = run_now(client, top)
    with client.app.state.database.session() as db:
        runs = list(db.scalars(select(Execution).where(Execution.workflow_id == itself).order_by(Execution.id)))
    # five runs at most, A calls B calls C … (M2: the depth is kept in the run itself, not read up its parents)
    assert status == "error" and len(runs) == 5 and [run.status for run in runs] == ["error"] * 5
    assert [run.call_depth for run in runs] == [0, 1, 2, 3, 4]
    deepest = steps_of(client, runs[-1].id)["r"]
    assert deepest.error["message"] == "Workflows call each other more than 5 deep."
    assert steps_of(client, top)["r"].error["message"] == "The workflow “{name}” failed (its run {run})."


def test_the_files_go_into_the_called_run_and_back(world):
    client, people, ids = world
    target = called(client, people, ids, "Files", [node("c", "calledByWorkflow", "Called", {"callers": "project"}),
                                                  node("g", "fromFile", "Read", {"format": "json"}, 200),
                                                  node("t", "toFile", "Write", {"format": "json", "file_name": "back.json"}, 400)],
                    [edge("c", "g"), edge("g", "t")])
    content = definition([node("m", "manualTrigger", "Start"), node("s", "set", "One", fields(("x", "1")), 200),
                          node("t", "toFile", "File", {"format": "json", "file_name": "one.json"}, 400),
                          node("r", "runWorkflow", "Run", {"workflow": target, "send": "all", "wait": True}, 600),
                          node("g", "fromFile", "Back", {"format": "json"}, 800)],
                         [edge("m", "s"), edge("s", "t"), edge("t", "r"), edge("r", "g")])
    parent = start(client, people["mia"], ids["Invoices"], content)
    status, steps = run_now(client, parent)
    assert status == "success" and steps["g"].outputs["main"][0]["json"] == {"x": "1"}
    ref = steps["r"].outputs["main"][0]["binary"]["data"]
    (child,) = children(client, parent)
    with client.app.state.database.session() as db:
        assert db.get(RunFile, ref["id"]).execution_id == parent
        sent = steps_of(client, child.id)["c"].outputs["main"][0]["binary"]["data"]
        assert db.get(RunFile, sent["id"]).execution_id == child.id


class _Stopper(NodeType):
    """A step for the test: it stops the calling run while the called one runs."""
    type = "testStopper"
    label = "Stopper"
    description = "Stops the caller."
    group = "logic"
    params: ClassVar[list[dict[str, Any]]] = []
    stop: ClassVar[threading.Event | None] = None

    @staticmethod
    def run_batch(ctx):
        _Stopper.stop.set()
        return {"main": list(ctx.items)}


def test_cancel_of_the_caller_stops_the_called_run(world, monkeypatch):
    client, people, ids = world
    monkeypatch.setitem(nodes.REGISTRY, "testStopper", _Stopper)
    target = called(client, people, ids, "Stopping", [node("c", "calledByWorkflow", "Called", {"callers": "project"}),
                                                     node("x", "set", "Before", fields(("y", "1")), 200),
                                                     node("s", "testStopper", "Stop", None, 400),
                                                     node("z", "set", "After", fields(("z", "1")), 600)],
                    [edge("c", "x"), edge("x", "s"), edge("s", "z")])
    stop = _Stopper.stop = threading.Event()
    parent = start(client, people["mia"], ids["Invoices"], caller(target))
    outcome, _steps = run_now(client, parent, stop=stop)
    (child,) = children(client, parent)
    assert outcome.status == "canceled" and child.status == "canceled" and "z" not in steps_of(client, child.id)


def test_insights_count_a_called_run_in_production(world):
    """M7: a run of a called workflow in production counts as its production run."""
    from flowyard.models import InsightsRollup
    from flowyard.runs.start import queue_run

    client, people, ids = world
    target = doubling(client, people, ids)
    with client.app.state.database.session() as db:
        content = db.get(Workflow, target).uat_version.definition
        workflow_versions.save(db, people["mia"], target, target="production", base_version=2, definition=content)
        saved = workflow_versions.save(db, people["mia"], ids["Invoices"], target="production", base_version=1,
                                       definition=caller(target))
        flow = db.get(Workflow, ids["Invoices"])
        parent = queue_run(db, flow, environment="production", start_node=caller(target)["nodes"][0],
                           definition=caller(target), version_number=saved.number, items=[{"json": {}}]).id
    assert run_now(client, parent)[0] == "success"
    with client.app.state.database.session() as db:
        counted = db.scalars(select(InsightsRollup).where(InsightsRollup.workflow_id == target)).all()
    assert sum(row.succeeded for row in counted if row.environment == "production") == 1  # every run counts (plan 30)


def test_the_editor_lists_the_workflows_it_may_run(world):
    """The parameter Workflow of Run a workflow offers those that start with When a workflow calls and let
    this one call them (plan 20, Task 7)."""
    from tests._world import API, sign_in

    client, people, ids = world
    mine = doubling(client, people, ids)
    anyone = doubling(client, people, ids, callers="any", name="Double for all")
    called(client, people, ids, "Manual", [node("m", "manualTrigger", "Start")], [])
    sign_in(client, people["mia"])
    listed = client.get(f"/api/v1/workflows/{ids['Invoices']}/callable-workflows", headers=API).json()["choices"]
    assert listed == [{"id": mine, "name": "Double"}, {"id": anyone, "name": "Double for all"}]
    listed = client.get(f"/api/v1/workflows/{ids['Notes']}/callable-workflows", headers=API).json()["choices"]
    assert listed == [{"id": anyone, "name": "Double for all"}]
    assert client.get(f"/api/v1/workflows/{ids['List']}/callable-workflows", headers=API).status_code == 404


# -- the review of plan 20 ----------------------------------------------------------------------------------
def grant(client, people, workflow_id, who, role):
    """`who` gets `role` in the workflow (a grant of their own, made again)."""
    from flowyard.models import WorkflowMember

    with client.app.state.database.session() as db:
        for row in db.scalars(select(WorkflowMember).where(WorkflowMember.workflow_id == workflow_id,
                                                           WorkflowMember.user_id == people[who].id)):
            db.delete(row)
        db.flush()
        db.add(WorkflowMember(workflow_id=workflow_id, user_id=people[who].id, role=role, added_by=people["mia"].id))


def test_a_call_acts_for_one_who_may_run_the_called_workflow(world):
    """C1: Otto may run Invoices, not see Secret; his run of Invoices calling Secret read its data."""
    client, people, ids = world
    secret = called(client, people, ids, "Secret", [node("c", "calledByWorkflow", "Called", {"callers": "project"}),
                                                   node("s", "set", "Pay", fields(("secret", "payroll-42")), 200)],
                    [edge("c", "s")])
    grant(client, people, ids["Invoices"], "otto", "editor")  # he may run content of his own
    parent = start(client, people["otto"], ids["Invoices"], caller(secret))
    status, steps = run_now(client, parent)
    assert status == "error" and children(client, parent) == []
    assert (steps["r"].error["message"], steps["r"].error["values"]) == ("The workflow to run is not there.", {})
    grant(client, people, secret, "otto", "viewer")  # he sees it now, yet may not run it
    status, steps = run_now(client, start(client, people["otto"], ids["Invoices"], caller(secret)))
    assert steps["r"].error["message"] == "The person this run acts for may not run “{name}”."
    grant(client, people, secret, "otto", "runner")
    status, _steps = run_now(client, start(client, people["otto"], ids["Invoices"], caller(secret)))
    assert status == "success"


def test_any_workflow_still_needs_one_who_may_run_it_and_never_names_it(world):
    """C1, I1: a workflow of Mia's open to any workflow; Otto's own workflow neither runs it nor learns
    its name, nor the name of any other workflow he does not see."""
    client, people, ids = world
    opened = doubling(client, people, ids, callers="any", name="Open to all", project="mia")
    for target in (opened, ids["Invoices"]):
        status, steps = run_now(client, start(client, people["otto"], ids["List"], caller(target)))
        assert (status, steps["r"].error["message"], steps["r"].error["values"]) == \
            ("error", "The workflow to run is not there.", {})


def test_a_run_nobody_started_acts_for_the_one_who_saved_its_version(world):
    """A webhook's or a schedule's run: the version's author chose the call."""
    from sqlalchemy import func

    from flowyard.models import WorkflowVersion
    from flowyard.runs.start import queue_run

    client, people, ids = world
    target = doubling(client, people, ids)
    grant(client, people, ids["Invoices"], "otto", "editor")

    def run_saved_by(who):
        content = caller(target)
        content["nodes"][3]["name"] = f"End of {who}"  # a version of its own (the same content is no new one)
        with client.app.state.database.session() as db:
            newest = db.scalar(select(func.max(WorkflowVersion.number)).where(WorkflowVersion.workflow_id == ids["Invoices"]))
            saved = workflow_versions.save(db, people[who], ids["Invoices"], target="uat", base_version=newest,
                                           definition=content)
            flow = db.get(Workflow, ids["Invoices"])
            made = queue_run(db, flow, environment="uat", start_node=content["nodes"][0], definition=content,
                             version_number=saved.number, items=[{"json": {}}])
            return made.id

    assert run_now(client, run_saved_by("mia"))[0] == "success"
    status, steps = run_now(client, run_saved_by("otto"))
    assert status == "error" and steps["r"].error["message"] == "The workflow to run is not there."


def test_the_editor_lists_only_what_the_person_may_run(world):
    from tests._world import API, sign_in

    client, people, ids = world
    target = doubling(client, people, ids)
    grant(client, people, ids["Invoices"], "otto", "editor")
    grant(client, people, target, "otto", "viewer")
    sign_in(client, people["otto"])
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/callable-workflows", headers=API).json()["choices"] == []
    grant(client, people, target, "otto", "runner")
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/callable-workflows", headers=API).json()["choices"] == \
        [{"id": target, "name": "Double"}]


def test_a_workflow_deleted_for_good_is_called_no_more(world):
    """I5: SQLite gives a new workflow the id of the deleted highest one; Run a workflow then called it."""
    from flowyard.models import WorkflowVersion
    from flowyard.runs import failure_actions

    client, people, ids = world
    target = doubling(client, people, ids)
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=caller(target))
    with client.app.state.database.session() as db:
        failure_actions.forget(db, workflow_id=target)
    with client.app.state.database.session() as db:
        kept = [node["params"].get("workflow") for version in db.scalars(select(WorkflowVersion).where(
            WorkflowVersion.workflow_id == ids["Invoices"])) for node in version.definition.get("nodes", [])
                if node["type"] == "runWorkflow"]
    assert kept == [None]


def test_a_call_that_waits_never_meets_the_queue_s_cap(world, monkeypatch):
    """M5: the cap of queued runs refused a call with Wait, which never waits in the queue."""
    from flowyard.runs import start as start_module

    client, people, ids = world
    target = doubling(client, people, ids)
    parent = start(client, people["mia"], ids["Invoices"], caller(target))
    monkeypatch.setattr(start_module, "MAX_QUEUED", 0)
    status, _steps = run_now(client, parent)
    assert status == "success"


def test_the_caller_s_time_running_out_in_the_called_run_says_so(world, monkeypatch):
    """M6: the caller said its call failed, not that its time ran out."""
    client, people, ids = world
    target = called(client, people, ids, "Slow", [node("c", "calledByWorkflow", "Called", {"callers": "project"}),
                                                 node("w", "wait", "Wait", {"seconds": 1}, 200)], [edge("c", "w")])
    monkeypatch.setattr(workers, "SECONDS_A_MINUTE", 0.01)  # a time limit of a fraction of a second
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], caller(target)))
    with client.app.state.database.session() as db:
        run = db.scalar(select(Execution).where(Execution.workflow_id == ids["Invoices"]).order_by(Execution.id.desc()))
        message = run.error_message
    assert status == "error" and message.startswith("The run took longer than")


def test_a_stop_of_the_server_interrupts_every_run_before_it_stops_any(world, monkeypatch):
    """M1: a called run saw its caller's stop before its own interrupt, and ended canceled (no Action on
    failure) instead of interrupted."""
    from flowyard.runs import queue

    client, _people, _ids = world
    workers_ = pool(client)
    events = {1: threading.Event(), 2: threading.Event()}
    workers_.running = {one: workers._Running("w", stop) for one, stop in events.items()}
    seen = []
    monkeypatch.setattr(queue, "interrupt", lambda db, execution_id, worker_id, now:
                        seen.append(any(stop.is_set() for stop in events.values())) or False)
    workers_.stop(grace=0)
    assert seen == [False, False] and all(stop.is_set() for stop in events.values())


def test_a_failed_call_and_a_called_run_link_to_each_other(world):
    """M3: the failure said only the called run's number; the called run did not say who called it."""
    from tests._world import API, sign_in

    client, people, ids = world
    failing = called(client, people, ids, "Failing", [node("c", "calledByWorkflow", "Called", {"callers": "project"}),
                                                     node("x", "set", "Divide", fields(("x", "{{ 1 / 0 }}")), 200)],
                     [edge("c", "x")])
    parent = start(client, people["mia"], ids["Invoices"], caller(failing))
    run_now(client, parent)
    (child,) = children(client, parent)
    sign_in(client, people["mia"])
    step = next(one for one in client.get(f"/api/v1/runs/{parent}", headers=API).json()["steps"] if one["node_id"] == "r")
    assert step["error"]["link"] == {"workflow": failing, "run": child.id}
    called_run = client.get(f"/api/v1/runs/{child.id}", headers=API).json()
    assert (called_run["parent_run"], called_run["parent_workflow"]) == (parent, ids["Invoices"])
