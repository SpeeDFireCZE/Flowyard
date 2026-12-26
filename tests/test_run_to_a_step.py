# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run to a step, and send the data of the last run on (spec 2026-11-29-flowyard-run-to-a-step-and-data-
steps-design.md; plan 19, Task 3): the steps before the chosen one that did not change since the last
run (nor the connections into them) give that run's data instead of running; a Webhook start with
nothing to take waits for a call."""
from __future__ import annotations

import copy
from datetime import timedelta

import pytest
from sqlalchemy import select

from flowyard.models import Execution, ExecutionStep, utcnow
from flowyard.projects import Invalid
from flowyard.runs import service, taken, workers
from tests._engine import definition, edge, fields, node
from tests._world import API, sign_in

FLOW = definition([node("m", "manualTrigger", "Start"), node("a", "set", "One", fields(("x", "1")), 200),
                   node("b", "set", "Two", fields(("y", "2")), 400), node("c", "set", "Side", fields(("z", "3")), 200, 200)],
                  [edge("m", "a"), edge("a", "b"), edge("m", "c")])


def run_now(client, run_id):
    """Run a queued run here, as a worker would."""
    with client.app.state.database.session() as db:
        run = db.get(Execution, run_id)
        run.status, run.started_at, run.worker_id, run.lease_until = "running", utcnow(), "w", utcnow() + timedelta(minutes=5)
    pool = workers.Workers(client.app.state.database, client.app.state.settings, client.app.state.files, count=0)
    pool._execute(run_id, "w")
    with client.app.state.database.session() as db:
        run = db.get(Execution, run_id)
        steps = db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run_id)
                           .order_by(ExecutionStep.position)).all()
        return run.status, {step.node_id: (step.reused, step.outputs) for step in steps}


def start(client, person, workflow_id, content, **values):
    with client.app.state.database.session() as db:
        return service.start_by_hand(db, person, workflow_id, definition=content, **values).id


def test_a_run_to_a_step_runs_only_the_way_there(world):
    client, people, ids = world
    run_id = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="a")
    status, steps = run_now(client, run_id)
    assert status == "success" and set(steps) == {"m", "a"} and not steps["a"][0]


def test_the_next_step_takes_the_data_of_the_last_run(world):
    """The owner, 29. 11.: the same data sent on to the next step, no new run of what was fine."""
    client, people, ids = world
    first = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="a")
    run_now(client, first)
    edited = copy.deepcopy(FLOW)
    edited["nodes"][2]["params"]["fields"][0]["value"] = "22"  # Two changed: it runs; One did not: taken
    second = start(client, people["mia"], ids["Invoices"], edited, stop_at="b", reuse_run=first)
    status, steps = run_now(client, second)
    assert status == "success" and set(steps) == {"m", "a", "b"}
    assert (steps["m"][0], steps["a"][0], steps["b"][0]) == (True, True, False)
    assert steps["b"][1]["main"][0]["json"] == {"x": "1", "y": "22"}


def test_a_changed_step_or_connection_runs_again_with_what_follows(world):
    client, people, ids = world
    first = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="b")
    run_now(client, first)
    changed = copy.deepcopy(FLOW)
    changed["nodes"][1]["params"]["fields"][0]["value"] = "9"  # One changed
    _status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], changed, stop_at="b", reuse_run=first))
    assert (steps["m"][0], steps["a"][0], steps["b"][0]) == (True, False, False)
    first = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="b")  # the one before was replaced (plan 26)
    run_now(client, first)
    rewired = copy.deepcopy(FLOW)
    rewired["edges"].append(edge("c", "b"))  # a new connection into Two
    _status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], rewired, stop_at="b", reuse_run=first))
    assert (steps["a"][0], steps["c"][0], steps["b"][0]) == (True, False, False)


def test_one_made_true_runs_the_step_again():
    """To Python 1 is True: the call with the new body gave the data of the old one."""
    one, moved = (node("h", "httpRequest", "Call", {"body": {"on": 1}}, at) for at in (0, 400))
    assert taken._same(one, moved) and not taken._same(one, node("h", "httpRequest", "Call", {"body": {"on": True}}))


def test_a_step_the_start_does_not_reach_is_refused(world):
    client, people, ids = world
    lonely = copy.deepcopy(FLOW)
    lonely["nodes"].append(node("x", "set", "Lonely", fields(("q", "1")), 600, 400))
    with client.app.state.database.session() as db, pytest.raises(Invalid) as refused:
        service.start_by_hand(db, people["mia"], ids["Invoices"], definition=lonely, stop_at="x")
    assert refused.value.problems[0].message == "The start does not reach this step."


HOOKED = definition([node("w", "webhookTrigger", "Hook", {"path": "to/step", "method": "POST"}),
                     node("a", "set", "One", fields(("x", "{{ json.body.n }}")), 200),
                     node("b", "set", "Two", fields(("y", "2")), 400)], [edge("w", "a"), edge("a", "b")])


def test_a_webhook_start_waits_for_a_call_unless_the_last_run_had_one(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    refused = client.post(f"/api/v1/workflows/{ids['Invoices']}/runs", json={"definition": HOOKED, "stop_at": "a"},
                          headers=API)
    assert refused.status_code == 422 and "waits for a call" in refused.text
    assert refused.json()["problems"][0]["field"] == "webhook_call"  # what the editor listens on
    listened = client.post(f"/api/v1/workflows/{ids['Invoices']}/test-webhook",
                           json={"node_id": "w", "definition": HOOKED, "stop_at": "a"}, headers=API)
    assert listened.status_code == 200 and client.post("/webhook-test/to/step", json={"n": 7}).status_code == 202
    called = client.get(f"/api/v1/workflows/{ids['Invoices']}/test-webhook", headers=API).json()["execution_id"]
    status, steps = run_now(client, called)
    assert status == "success" and set(steps) == {"w", "a"} and steps["a"][1]["main"][0]["json"]["x"] == 7
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/runs",
                         json={"definition": HOOKED, "stop_at": "b", "reuse_run": called}, headers=API)
    assert answer.status_code == 202  # the call's data again, no new call
    status, steps = run_now(client, answer.json()["id"])
    assert (steps["w"][0], steps["a"][0], steps["b"][0]) == (True, True, False)
    with client.app.state.database.session() as db:  # kept once, in the records of its steps (review of plan 19)
        assert db.get(Execution, answer.json()["id"]).reused is None
    run = client.get(f"/api/v1/runs/{answer.json()['id']}", headers=API).json()
    assert run["stop_at"] == "b" and [step["reused"] for step in run["steps"]] == [True, True, False]
    # plan 20: the run that called it (none here) and how many batches of a loop each step ran
    assert run["parent_run"] is None and [step["times"] for step in run["steps"]] == [1, 1, 1]


# -- the review of plan 19 ---------------------------------------------------------------------------------
def first_then(client, people, ids, flow, first_stop, second_flow, second_stop):
    first = start(client, people["mia"], ids["Invoices"], flow, stop_at=first_stop)
    run_now(client, first)
    second = start(client, people["mia"], ids["Invoices"], second_flow, stop_at=second_stop, reuse_run=first)
    return first, second, run_now(client, second)


def test_a_step_after_one_that_runs_again_runs_again_too(world):
    """I2: Side reads One by an expression; One changed, so Side's data no longer hold."""
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), node("a", "set", "One", fields(("x", "1")), 200),
                       node("s", "set", "Side", fields(("z", "{{ steps['One'][0].x }}")), 200, 200),
                       node("e", "merge", "End", {"mode": "append"}, 400)],
                      [edge("m", "a"), edge("m", "s"), {"from": "a", "output": "main", "to": "e", "input": "a"},
                       {"from": "s", "output": "main", "to": "e", "input": "b"}])
    changed = copy.deepcopy(flow)
    changed["nodes"][1]["params"]["fields"][0]["value"] = "9"
    _first, _second, (status, steps) = first_then(client, people, ids, flow, "e", changed, "e")
    assert status == "success" and (steps["a"][0], steps["s"][0]) == (False, False)
    assert steps["s"][1]["main"][0]["json"]["z"] == "9"


def test_the_branches_of_if_and_both_inputs_of_merge_are_taken(world):
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), node("n", "set", "Two", fields(("n", "2")), 200),
                       node("i", "if", "Big?", {"conditions": [{"left": "{{ json.n }}", "operator": "greater", "right": "1"}]}, 400),
                       node("t", "set", "Yes", fields(("big", "yes")), 600),
                       node("f", "set", "No", fields(("big", "no")), 600, 200),
                       node("j", "merge", "Join", {"mode": "append"}, 800),
                       node("e", "set", "End", fields(("end", "1")), 1000)],
                      [edge("m", "n"), edge("n", "i"), edge("i", "t", "true"), edge("i", "f", "false"), {"from": "t", "output": "main", "to": "j", "input": "a"},
                       {"from": "f", "output": "main", "to": "j", "input": "b"}, edge("j", "e")])
    _first, _second, (status, steps) = first_then(client, people, ids, flow, "j", flow, "e")
    assert status == "success" and all(steps[one][0] for one in "mnitfj") and not steps["e"][0]
    assert [one["json"]["big"] for one in steps["e"][1]["main"]] == ["yes"]
    assert steps["i"][1]["false"] == []


def test_a_renamed_step_or_another_credential_runs_again(world):
    client, people, ids = world
    renamed = copy.deepcopy(FLOW)
    renamed["nodes"][1]["name"] = "First"  # expressions read steps by their names
    _first, _second, (_status, steps) = first_then(client, people, ids, FLOW, "b", renamed, "b")
    assert (steps["m"][0], steps["a"][0]) == (True, False)
    # a step whose credential changed (plan 21: a slot the step takes; a hash never reads it)
    hashing = definition([node("m", "manualTrigger", "Start"),
                          dict(node("c", "crypto", "Hash", {"operation": "hash", "value": "x", "algorithm": "sha256",
                                                            "into": "h"}, 200), credentials={"secret": 7}),
                          node("e", "noOp", "End", None, 400)], [edge("m", "c"), edge("c", "e")])
    other = copy.deepcopy(hashing)
    other["nodes"][1]["credentials"] = {"secret": 8}
    _first, _second, (_status, steps) = first_then(client, people, ids, hashing, "e", other, "e")
    assert (steps["m"][0], steps["c"][0]) == (True, False)


def test_only_a_run_in_uat_is_taken(world):
    client, people, ids = world
    first = start(client, people["mia"], ids["Invoices"], FLOW, stop_at="b")
    run_now(client, first)
    with client.app.state.database.session() as db:
        db.get(Execution, first).environment = "production"
    _status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], FLOW, stop_at="b", reuse_run=first))
    assert not any(reused for reused, _outputs in steps.values())


FILED = definition([node("m", "manualTrigger", "Start"), node("a", "set", "One", fields(("x", "1")), 200),
                    node("t", "toFile", "File", {"format": "json", "file_name": "one.json"}, 400),
                    node("g", "fromFile", "Back", {"format": "json"}, 600)],
                   [edge("m", "a"), edge("a", "t"), edge("t", "g")])


def test_the_files_of_taken_data_go_into_the_new_run(world):
    """I1: a taken item's file was the last run's; the new run gets its own copy, so a step reads it
    and the run's page links it."""
    from flowyard.models import RunFile

    client, people, ids = world
    first, second, (status, steps) = first_then(client, people, ids, FILED, "g", FILED, "g")
    assert status == "success" and steps["t"][0] and not steps["g"][0]
    assert steps["g"][1]["main"][0]["json"] == {"x": "1"}
    ref = steps["t"][1]["main"][0]["binary"]["data"]
    with client.app.state.database.session() as db:
        assert db.get(RunFile, ref["id"]).execution_id == second
        assert service.file(db, people["mia"], second, ref["id"]).name == "one.json"
        # the first was the person's debug run before: replaced, its files with it (plan 26)
        assert {row.execution_id for row in db.scalars(select(RunFile))} == {second}
        assert first not in {run.id for run in db.scalars(select(Execution))}


def test_a_file_of_the_last_run_that_is_gone_runs_its_step_again(world):
    from flowyard.models import RunFile

    client, people, ids = world
    first = start(client, people["mia"], ids["Invoices"], FILED, stop_at="g")
    run_now(client, first)
    with client.app.state.database.session() as db:
        for row in db.scalars(select(RunFile).where(RunFile.execution_id == first)):
            db.delete(row)
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], FILED, stop_at="g", reuse_run=first))
    assert status == "success" and (steps["a"][0], steps["t"][0]) == (True, False)


def test_a_taken_step_keeps_its_first_error(world):
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"),
                       node("a", "dateTime", "Fail", {"operation": "format", "value": "nope", "into": "t"}, 200,
                            settings={"on_error": "continue"}),
                       node("b", "set", "Two", fields(("y", "2")), 400)], [edge("m", "a"), edge("a", "b")])
    first = start(client, people["mia"], ids["Invoices"], flow, stop_at="a")
    run_now(client, first)
    with client.app.state.database.session() as db:  # read now: the next debug run replaces it (plan 26)
        before = db.scalar(select(ExecutionStep.error).where(ExecutionStep.execution_id == first, ExecutionStep.node_id == "a"))
    second = start(client, people["mia"], ids["Invoices"], flow, stop_at="b", reuse_run=first)
    run_now(client, second)
    with client.app.state.database.session() as db:
        after = db.scalar(select(ExecutionStep.error).where(ExecutionStep.execution_id == second, ExecutionStep.node_id == "a"))
    assert before and after == before


def test_the_files_a_run_already_has_count_in_its_cap(world, monkeypatch):
    """A webhook's call stores its files before the run; they counted for nothing in the run's cap."""
    import io

    client, people, ids = world
    monkeypatch.setattr(workers.instance_settings, "run_files_max_bytes", lambda db: 100)
    run_id = start(client, people["mia"], ids["Invoices"], FILED, stop_at="t")
    with client.app.state.database.session() as db:
        client.app.state.files.put(db, io.BytesIO(b"x" * 95), execution_id=run_id, name="call.bin", mime="text/plain",
                                   max_bytes=1000, run_left=1000)
    status, steps = run_now(client, run_id)
    with client.app.state.database.session() as db:
        error = db.scalar(select(ExecutionStep.error).where(ExecutionStep.execution_id == run_id, ExecutionStep.node_id == "t"))
    assert status == "error" and error["message"] == "The files of this run would take more room together than they may."


# -- plan 20, Task 6: loops ---------------------------------------------------------------------------------
LOOPED = definition([node("m", "manualTrigger", "Start"), node("a", "set", "One", fields(("x", "1")), 200),
                     node("l", "loop", "Loop", {"batch_size": 1}, 400), node("b", "set", "Each", fields(("y", "2")), 600),
                     node("d", "noOp", "After", None, 800)],
                    [edge("m", "a"), edge("a", "l"), edge("l", "b", "batch"),
                     {"from": "b", "output": "main", "to": "l", "input": "back"}, edge("l", "d", "done")])


def test_a_loop_and_what_follows_it_are_never_taken(world):
    client, people, ids = world
    _first, _second, (status, steps) = first_then(client, people, ids, LOOPED, "d", LOOPED, "d")
    assert status == "success"
    assert {one: steps[one][0] for one in "malbd"} == {"m": True, "a": True, "l": False, "b": False, "d": False}


def test_a_run_to_a_step_of_a_loop_s_body(world):
    client, people, ids = world
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], LOOPED, stop_at="b"))
    assert status == "success" and set(steps) == {"m", "a", "l", "b"}


def test_a_loop_without_a_way_back_is_never_taken_either(world):
    """Its body's record joins its batches: taken, each batch would get all of them."""
    client, people, ids = world
    open_loop = definition(LOOPED["nodes"], [one for one in LOOPED["edges"] if one["input"] != "back"])
    from flowyard.models import Workflow
    from flowyard.runs.taken import taken

    first = start(client, people["mia"], ids["Invoices"], open_loop, stop_at="d")
    run_now(client, first)
    with client.app.state.database.session() as db:  # asked now: the next debug run replaces it (plan 26)
        assert sorted(taken(db, db.get(Workflow, ids["Invoices"]), open_loop, "m", "d", first,
                            actor_id=people["mia"].id)) == ["a", "m"]  # her own run (audit of 12. 12.)
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], open_loop, stop_at="d", reuse_run=first))
    assert status == "success" and (steps["l"][0], steps["b"][0], steps["d"][0]) == (False, False, False)
    assert steps["b"][1]["main"] == [{"json": {"x": "1", "y": "2"}}]


def test_a_package_s_call_and_what_follows_are_never_taken(world):
    """Review of plan 38, I5: a step changed inside a package was not seen; its Run package's old output was reused."""
    from tests.test_packages import flow as packaged

    client, people, ids = world
    before = packaged()
    before["nodes"][4]["params"] = fields(("twice", "2"))
    after = packaged()
    after["nodes"][4]["params"] = fields(("twice", "3"))
    _first, _second, (status, steps) = first_then(client, people, ids, before, "after", after, "after")
    assert status == "success" and steps["m"][0] and not steps["c"][0] and not steps["after"][0]


def test_a_run_of_before_the_update_is_taken_as_its_steps_are_now(world):  # review of plans 64-67, minor 13
    """The last run's copy holds a Sort of version 1; the editor's is version 2 of the same: taken, not run again."""
    client, people, ids = world
    sort = node("s", "sort", "Sort", {"field1": "x"}, 400)
    flow = definition([node("m", "manualTrigger", "Start"), node("a", "set", "One", fields(("x", "1")), 200), sort,
                       node("b", "set", "Two", fields(("y", "2")), 600)], [edge("m", "a"), edge("a", "s"), edge("s", "b")])
    first = start(client, people["mia"], ids["Invoices"], flow, stop_at="s")
    run_now(client, first)
    with client.app.state.database.session() as db:  # a copy of before the update: version 1, as 1.1.0 kept it
        db.get(Execution, first).definition = copy.deepcopy(flow)
        db.commit()
    second = start(client, people["mia"], ids["Invoices"], flow, stop_at="b", reuse_run=first)
    _status, steps = run_now(client, second)
    assert (steps["a"][0], steps["s"][0], steps["b"][0]) == (True, True, False)
