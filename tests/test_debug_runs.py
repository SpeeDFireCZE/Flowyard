# SPDX-License-Identifier: AGPL-3.0-or-later
"""Debug runs (spec 2026-11-29-flowyard-debug-runs-design.md; plan 26): every run to a step is a debug run, one per
workflow and person, listed nowhere among the runs, counted nowhere; a run up to a step without it."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from flowyard import instance_settings
from flowyard.models import AuditEvent, Execution, InsightsRollup, utcnow
from flowyard.runs import upkeep
from tests._world import sign_in
from tests.test_run_to_a_step import FLOW, run_now, start


def debug_of(client, run_id):
    with client.app.state.database.session() as db:
        return db.get(Execution, run_id).debug


def test_a_run_to_a_step_is_a_debug_run_and_listed_nowhere(world):
    client, people, ids = world
    debug = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="a")
    run_now(client, debug)
    whole = start(client, people["mia"], ids["Invoices"], FLOW)
    run_now(client, whole)
    assert debug_of(client, debug) is True and debug_of(client, whole) is False
    sign_in(client, people["mia"])
    listed = client.get(f"/api/v1/workflows/{ids['Invoices']}/runs").json()["items"]
    assert [run["id"] for run in listed] == [whole]
    assert client.get(f"/api/v1/runs/{debug}").json()["debug"] is True
    assert client.get(f"/api/v1/runs/{whole}").json()["debug"] is False
    with client.app.state.database.session() as db:
        counted = db.scalar(select(func.sum(InsightsRollup.succeeded + InsightsRollup.failed)).where(
            InsightsRollup.workflow_id == ids["Invoices"], InsightsRollup.environment == "uat",
            InsightsRollup.span == "hour"))  # plan 30: every run counts in its environment
        started = db.scalars(select(AuditEvent.details).where(AuditEvent.action == "workflow.run_started")
                             .order_by(AuditEvent.id)).all()
    assert counted == 1  # the whole run only
    assert [one.get("debug", False) for one in started] == [True, False]


def test_the_retention_counts_no_debug_run(world):
    client, people, ids = world
    whole = start(client, people["mia"], ids["Invoices"], FLOW)
    run_now(client, whole)
    debug = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="a")
    run_now(client, debug)
    database = client.app.state.database
    with database.session() as db:
        instance_settings.set(db, "runs.keep_per_workflow", "1")
    upkeep.delete_old(database, utcnow())
    with database.session() as db:
        assert db.get(Execution, whole) is not None  # the newer debug run does not push the recorded one out


# --- one debug run per workflow and person (Task 2) -------------------------------------------------

def exists(client, run_id):
    with client.app.state.database.session() as db:
        return db.get(Execution, run_id) is not None


def test_the_older_debug_run_goes_once_the_new_one_ended(world):
    """Its data and files are taken first (Review Focus 1): the old one stays while the new one waits."""
    from flowyard.models import RunFile
    from tests.test_run_to_a_step import FILED

    client, people, ids = world
    first = start(client, people["mia"], ids["Invoices"], FILED, stop_at="g")
    run_now(client, first)
    second = start(client, people["mia"], ids["Invoices"], FILED, stop_at="g", reuse_run=first)
    assert exists(client, first)  # queued: the new one has not taken the files yet
    status, steps = run_now(client, second)
    assert status == "success" and steps["t"][0]  # taken, with its file copied
    assert not exists(client, first)
    with client.app.state.database.session() as db:
        assert {row.execution_id for row in db.scalars(select(RunFile))} == {second}
    folder = client.app.state.files.root / str(first)
    assert not folder.exists()


def test_another_person_s_debug_run_stays(world):
    from tests._world import set_role

    client, people, ids = world
    set_role(client.app.state.database, ids["finance"], people["otto"], "editor")
    otto = start(client, people["otto"], ids["Invoices"], FLOW, stop_at="a")
    run_now(client, otto)
    run_now(client, start(client, people["mia"], ids["Invoices"], FLOW, stop_at="a"))
    run_now(client, start(client, people["mia"], ids["Invoices"], FLOW, stop_at="b"))
    assert exists(client, otto)


def test_one_still_waiting_keeps_the_old_one_and_the_upkeep_takes_the_rest_later(world):
    """Review Focus 1: while a newer debug run of the person still waits, nothing it may take from is deleted."""
    client, people, ids = world
    first = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="a")
    run_now(client, first)
    waiting = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="b", reuse_run=first)
    third = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="b", reuse_run=first)
    run_now(client, third)
    assert exists(client, first) and exists(client, waiting)
    run_now(client, waiting)
    assert not exists(client, first)
    assert upkeep.delete_debug(client.app.state.database) == 1  # the older of the two that ended
    assert not exists(client, waiting) and exists(client, third)


@pytest.mark.parametrize("by_upkeep", [False, True])
def test_one_that_waits_for_an_answer_holds_no_others(world, by_upkeep):
    """It waits for days and has copies of what it took (second review of plan 99): every later debug run stayed beside it, with its files."""
    client, people, ids = world
    asks, old, new = (start(client, people["mia"], ids["Invoices"], FLOW, stop_at="a") for _ in range(3))
    with client.app.state.database.session() as db:
        db.get(Execution, asks).status = "waiting"
        for one in (old, new):
            db.get(Execution, one).status = "success"
        if not by_upkeep:
            assert upkeep.replace_debug(db, new) == [old]
    if by_upkeep:
        assert upkeep.delete_debug(client.app.state.database) == 1
    assert exists(client, asks) and exists(client, new) and not exists(client, old)


def test_the_upkeep_removes_orphaned_and_old_debug_runs(world):
    from datetime import timedelta

    client, people, ids = world
    gone = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="a")
    run_now(client, gone)
    old = start(client, people["mia"], ids["Notes"], FLOW, stop_at="a")
    run_now(client, old)
    with client.app.state.database.session() as db:
        db.get(Execution, gone).triggered_by = None  # its person deleted
        db.get(Execution, old).queued_at = utcnow() - timedelta(days=400)
    assert upkeep.delete_debug(client.app.state.database) == 1
    upkeep.delete_old(client.app.state.database, utcnow())
    assert not exists(client, gone) and not exists(client, old)


# --- up to a step, without it (Task 3) ----------------------------------------------------------------

def test_up_to_a_merge_runs_both_branches_not_the_merge(world):
    from tests._engine import definition, edge, fields, node

    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), node("a", "set", "One", fields(("x", "1")), 200),
                       node("c", "set", "Side", fields(("z", "3")), 200, 200),
                       node("j", "merge", "Join", {"mode": "append"}, 400),
                       node("e", "set", "End", fields(("end", "1")), 600)],
                      [edge("m", "a"), edge("m", "c"), {"from": "a", "output": "main", "to": "j", "input": "a"},
                       {"from": "c", "output": "main", "to": "j", "input": "b"}, edge("j", "e")])
    run_id = start(client, people["mia"], ids["Invoices"], flow, stop_at="j", stop_before=True)
    status, steps = run_now(client, run_id)
    assert status == "success" and set(steps) == {"m", "a", "c"}
    with client.app.state.database.session() as db:
        run = db.get(Execution, run_id)
        assert (run.debug, run.stop_at, run.stop_before) == (True, "j", True)


def test_stop_before_without_a_step_or_at_the_start_is_refused(world):
    from flowyard.projects import Invalid

    client, people, ids = world
    for values, field in (({"stop_before": True}, "stop_before"), ({"stop_at": "m", "stop_before": True}, "stop_before")):
        try:
            start(client, people["mia"], ids["Invoices"], FLOW, **values)
        except Invalid as refused:
            assert [problem.field for problem in refused.problems] == [field]
        else:
            raise AssertionError(values)
    sign_in(client, people["mia"])
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/runs", headers={"X-Flowyard": "1"},
                         json={"definition": FLOW, "stop_before": True})
    assert answer.status_code == 422 and [one["field"] for one in answer.json()["problems"]] == ["stop_before"]


def test_up_to_a_step_takes_the_last_run_s_data(world):
    client, people, ids = world
    first = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="a")
    run_now(client, first)
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], FLOW, stop_at="b", stop_before=True,
                                          reuse_run=first))
    assert status == "success" and set(steps) == {"m", "a"} and steps["m"][0] and steps["a"][0]  # nothing new run


def test_a_listened_call_runs_up_to_the_step_as_a_debug_run(world):
    """Review Focus 3."""
    from tests.test_webhook_tests import HOOKED

    client, people, ids = world
    hooked = {**HOOKED, "nodes": [*HOOKED["nodes"], {**HOOKED["nodes"][1], "id": "t", "name": "Then", "position": [400, 0]}],
              "edges": [*HOOKED["edges"], {"from": "s", "output": "main", "to": "t", "input": "main"}]}
    sign_in(client, people["mia"])
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/test-webhook", headers={"X-Flowyard": "1"},
                         json={"node_id": "w", "definition": hooked, "stop_at": "t", "stop_before": True})
    assert answer.status_code == 200, answer.text
    assert client.post("/webhook-test/hook/test", json={"n": 5}).status_code == 202
    with client.app.state.database.session() as db:
        run = db.scalars(select(Execution).where(Execution.workflow_id == ids["Invoices"])).one()
        assert (run.debug, run.stop_at, run.stop_before) == (True, "t", True)
    status, steps = run_now(client, run.id)
    assert status == "success" and set(steps) == {"w", "s"}


# --- the editor's last run (Task 4) ------------------------------------------------------------------

def test_editor_run_is_the_person_s_newest_of_the_editor(world):
    from tests._world import set_role

    client, people, ids = world
    asked = f"/api/v1/workflows/{ids['Invoices']}/editor-run"
    sign_in(client, people["mia"])
    assert client.get(asked).status_code == 204  # none yet: no content (a 404 would be a console error each time)
    whole = start(client, people["mia"], ids["Invoices"], FLOW)
    run_now(client, whole)
    assert client.get(asked).json()["id"] == whole
    debug = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="a")
    run_now(client, debug)
    found = client.get(asked).json()
    assert (found["id"], found["debug"]) == (debug, True) and found["steps"] and found["definition"] == FLOW
    set_role(client.app.state.database, ids["finance"], people["otto"], "editor")
    theirs = start(client, people["otto"], ids["Invoices"], FLOW, stop_at="b")
    run_now(client, theirs)
    assert client.get(asked).json()["id"] == debug  # never another's
    sign_in(client, people["otto"])
    assert client.get(asked).json()["id"] == theirs
    assert client.get(f"/api/v1/workflows/{ids['Notes']}/editor-run").status_code == 404  # not one they see


# --- the review of plan 26 ----------------------------------------------------------------------------

def test_up_to_a_loop_without_it_runs_the_steps_before_not_its_body(world):
    """Review I2: the body of the loop left out, as the loop is."""
    from tests.test_run_to_a_step import LOOPED

    client, people, ids = world
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], LOOPED, stop_at="l", stop_before=True))
    assert status == "success" and set(steps) == {"m", "a"}


def test_a_runner_s_editor_finds_their_run_of_the_uat_version(world):
    """Review I3: one below an editor runs the UAT version, and finds it again; an editor's run of a saved version
    (the workflow's page) or a production run is no editor run (review M7)."""
    from flowyard import workflow_versions
    from tests._world import set_role

    client, people, ids = world
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat",
                               base_version=1, definition=FLOW)
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    theirs = start(client, people["otto"], ids["Invoices"], None, stop_at="a")
    run_now(client, theirs)
    sign_in(client, people["otto"])
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/editor-run").json()["id"] == theirs
    saved = start(client, people["mia"], ids["Invoices"], None)  # the workflow's page: the UAT version
    run_now(client, saved)
    sign_in(client, people["mia"])
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/editor-run").status_code == 204
    with client.app.state.database.session() as db:
        db.get(Execution, saved).environment = "production"
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/editor-run").status_code == 204


def test_another_s_listened_call_is_not_given_to_one_s_editor(world):
    """Review M2: the run a call started is the listener's."""
    from tests._world import set_role
    from tests.test_webhook_tests import HOOKED

    client, people, ids = world
    set_role(client.app.state.database, ids["finance"], people["otto"], "editor")
    sign_in(client, people["mia"])
    client.post(f"/api/v1/workflows/{ids['Invoices']}/test-webhook", headers={"X-Flowyard": "1"},
                json={"node_id": "w", "definition": HOOKED, "stop_at": "s"})
    assert client.post("/webhook-test/hook/test", json={"n": 5}).status_code == 202
    mine = client.get(f"/api/v1/workflows/{ids['Invoices']}/test-webhook").json()
    sign_in(client, people["otto"])
    theirs = client.get(f"/api/v1/workflows/{ids['Invoices']}/test-webhook").json()
    assert mine["execution_id"] and theirs["execution_id"] is None


def test_the_preview_of_a_step_not_run_reads_its_input_before(world):
    """Review M4: an expression under a field of a step that has not run reads what the steps before it gave."""
    client, people, ids = world
    run_id = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="a")
    run_now(client, run_id)
    sign_in(client, people["mia"])
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/expression-preview", headers={"X-Flowyard": "1"},
                         json={"value": "{{ json.x }}", "run": run_id, "node": "b"})
    assert answer.json() == {"ran": True, "result": "1", "error": None}
    nothing = client.post(f"/api/v1/workflows/{ids['Invoices']}/expression-preview", headers={"X-Flowyard": "1"},
                          json={"value": "{{ json.x }}", "run": run_id, "node": "c"})  # Side: its start ran
    assert nothing.json()["ran"] is True
