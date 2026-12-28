# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a run keeps and who reads it (audit of 24. 12. 2026): files given to another run, a credential's values as numbers
and in files' names, the names of called workflows, what a look at a run reads of the database, previews one at a time."""
from __future__ import annotations

import io
import json
import threading
import time
from tests._speed import slower
from typing import Any, ClassVar

import pytest
from sqlalchemy import event, select

from flowyard import nodes
from flowyard.credentials import service as credentials
from flowyard.engine import expressions
from flowyard.models import Execution, ExecutionStep, RunFile, Workflow, utcnow
from flowyard.nodes.base import NodeType, StepContext
from flowyard.runs import preview, records, service
from tests._engine import context, definition, edge, fields, node
from tests._world import API, set_role, sign_in, until
from tests.test_calls import called, caller, children, doubling, run_now, start


# --- files given to another run -----------------------------------------------------------------------------------------------

class _File(NodeType):
    type, label, description, group = "testFile", "A file", "Makes a file.", "action"
    params: ClassVar[list[dict[str, Any]]] = []

    @staticmethod
    def run_item(ctx, index, item):
        ref = ctx.run.save_file(io.BytesIO(b"x" * 1000), "big.bin", "application/octet-stream")
        return [{"json": {}, "binary": {"file": ref.to_json()}}]


@pytest.mark.parametrize("links", [True, False])
def test_a_file_sent_to_a_sub_workflow_is_the_same_on_the_disk(world, monkeypatch, links):
    """It was copied while the write lock of SQLite was held: nobody else wrote until a gigabyte was over."""
    import os

    monkeypatch.setitem(nodes.REGISTRY, "testFile", _File)
    if not links:
        monkeypatch.setattr(os, "link", lambda *_paths: (_ for _ in ()).throw(OSError("no links here")))
    client, people, ids = world
    target = called(client, people, ids, "Takes it", [node("c", "calledByWorkflow", "Called", {"callers": "project"}),
                                                      node("n", "noOp", "Pass", None, 200)], [edge("c", "n")])
    flow = definition([node("m", "manualTrigger", "Start"), node("f", "testFile", "File", None, 200),
                       node("r", "runWorkflow", "Run", {"workflow": target, "send": "all", "wait": True}, 400)],
                      [edge("m", "f"), edge("f", "r")])
    run_id = start(client, people["mia"], ids["Invoices"], flow)
    status, steps = run_now(client, run_id)
    assert status == "success"
    child, files = children(client, run_id)[0].id, client.app.state.files
    with client.app.state.database.session() as db:
        rows = db.scalars(select(RunFile).order_by(RunFile.execution_id)).all()
        assert [row.execution_id for row in rows] == [run_id, run_id, child]  # sent there and given back
        paths = [files._folder(row.execution_id) / row.id for row in rows]
        assert len({path.stat().st_ino for path in paths}) == (1 if links else 3)
    files.forget(child)  # each run's folder goes on its own
    given_back = steps["r"].outputs["main"][0]["binary"]["file"]["id"]
    with files.open(run_id, given_back) as opened:
        assert opened.read() == b"x" * 1000


@pytest.mark.parametrize("value", ['{{ {"linux": {"id": "sha256:1a2b", "size": 5}} }}', '{{ {"linux": "sha256:1a2b"} }}'])
def test_data_with_a_field_binary_of_their_own_go_to_a_sub_workflow(world, value):
    """An answer such as {"binary": {"linux": {"id": …}}} was taken for files that are gone."""
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"),
                       node("s", "set", "Release", fields(("n", "{{ 3 }}"), ("binary", value)), 200),
                       node("r", "runWorkflow", "Run", {"workflow": doubling(client, people, ids), "send": "all",
                                                        "wait": True}, 400)], [edge("m", "s"), edge("s", "r")])
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], flow))
    assert status == "success", steps["r"].error


def test_a_file_that_is_gone_from_the_disk_is_not_found(world):
    client, people, ids = world
    with client.app.state.database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat", trigger_type="manualTrigger",
                             start_node_id="m", definition=definition([node("m", "manualTrigger", "Start")], []),
                             version_number=None, triggered_by=people["mia"].id)
        ref = client.app.state.files.put(db, io.BytesIO(b"x"), execution_id=run.id, name="a.txt", mime="text/plain",
                                         max_bytes=10, run_left=10)
        run_id = run.id
    sign_in(client, people["mia"])
    addresses = [f"/api/v1/runs/{run_id}/files/{ref.id}", f"/workflows/{ids['Invoices']}/runs/{run_id}/files/{ref.id}"]
    assert [client.get(one).status_code for one in addresses] == [200, 200]
    client.app.state.files.forget(run_id)
    assert [client.get(one).status_code for one in addresses] == [404, 404]


# --- a credential's values --------------------------------------------------------------------------------------------------------

class _Login(NodeType):
    """A service that answers with what it was given: the token as a text and as a number."""
    type, label, description, group = "testLogin", "Login", "Signs in.", "action"
    params: ClassVar[list[dict[str, Any]]] = [{"name": "break", "label": "Break", "kind": "switch", "default": False}]
    credential_slots: ClassVar[list[dict[str, Any]]] = [{"name": "auth", "label": "Auth", "types": ["bearer"]}]

    @staticmethod
    def run_item(ctx, index, item):
        token = ctx.credential("auth")["token"]
        if ctx.param("break", index):
            raise RuntimeError("x" * 470 + token)  # a library's own error with a long text before the value
        return [{"json": {"as_text": token, "as_number": int(token), "status": 200}}]


def test_a_secret_is_masked_as_a_number_in_a_file_s_name_and_where_a_text_is_cut(world, monkeypatch):
    monkeypatch.setitem(nodes.REGISTRY, "testLogin", _Login)
    client, people, ids = world
    database = client.app.state.database
    with database.session() as db:
        credential = credentials.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="PIN",
                                        type="bearer", production={"token": "73916482"}, production_hosts="api.example.com",
                                        uat_uses_production=True).id
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("u", "testLogin", "Login", None, 200), credentials={"auth": credential}),
                       node("f", "toFile", "To a file", {"format": "json", "file_name": "report-{{ json.as_text }}.json"}, 400)],
                      [edge("m", "u"), edge("u", "f")])
    run_id = start(client, people["mia"], ids["Invoices"], flow)
    status, steps = run_now(client, run_id)
    assert status == "success"
    assert steps["u"].outputs["main"][0]["json"] == {"as_text": "••••", "as_number": "••••", "status": 200}
    with database.session() as db:
        assert db.scalars(select(RunFile.name).where(RunFile.execution_id == run_id)).all() == ["report-••••.json"]
    flow["nodes"][1]["params"] = {"break": True}
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], flow))
    said = steps["u"].error["values"]["detail"]
    assert status == "error" and said.endswith("x••••") and "7391" not in said


# --- who reads it ------------------------------------------------------------------------------------------------------------------

def test_a_called_workflow_is_named_only_to_who_sees_it(world):
    client, people, ids = world
    target = called(client, people, ids, "Lay off the Brno office",
                    [node("c", "calledByWorkflow", "Called", {"callers": "any"}),
                     node("x", "stopAndError", "Stop", {"message": "x"}, 200)], [edge("c", "x")], project="mia")
    run_id = start(client, people["mia"], ids["Invoices"], caller(target))
    run_now(client, run_id)
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    addresses = [f"/api/v1/runs/{run_id}", f"/api/v1/runs/{run_id}/steps/r", f"/api/v1/workflows/{ids['Invoices']}/runs",
                 f"/workflows/{ids['Invoices']}/runs/{run_id}?step=r"]
    sign_in(client, people["mia"])
    assert all("Lay off the Brno office" in client.get(one).text for one in addresses[:3])
    assert client.get(addresses[1]).json()["error"]["link"]["workflow"] == target
    sign_in(client, people["otto"])
    assert client.get(f"/api/v1/workflows/{target}").status_code == 404
    shown = [client.get(one).text for one in addresses]
    assert not any("Lay off" in one for one in shown)
    assert "The workflow “a workflow you do not see” failed" in client.get(addresses[0]).json()["error"]
    assert client.get(addresses[1]).json()["error"]["link"] is None


@pytest.mark.database
def test_a_look_at_a_run_reads_none_of_its_data(world):
    """The editor asks every second: 60 MB came out of the database for an answer of 16 KB."""
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("x", "1")), 200)], [edge("m", "s")])
    run_id = start(client, people["mia"], ids["Invoices"], flow)
    run_now(client, run_id)
    sign_in(client, people["mia"])
    seen: list[str] = []
    event.listen(client.app.state.database.engine, "before_cursor_execute", lambda *given: seen.append(given[2]))

    def read(answer) -> str:
        found, said = " ".join(seen), answer.status_code
        seen.clear()
        assert said == 200, answer.text
        return found

    data = ("execution_steps.input,", "execution_steps.outputs,", "execution_steps.log,")
    whole = read(client.get(f"/api/v1/runs/{run_id}"))
    assert "execution_steps.position" in whole and not any(one in whole for one in data)
    assert "executions.definition" not in read(client.get(f"/api/v1/workflows/{ids['Invoices']}/runs"))
    asked = {"run": run_id, "node": "s"}
    ask = f"/api/v1/workflows/{ids['Invoices']}/expression-preview"
    assert "execution_steps.outputs," not in read(client.post(ask, json={"value": "{{ json }}", **asked}, headers=API))
    got = client.post(ask, json={"value": "{{ steps['Start'] | length }}", **asked}, headers=API)
    assert got.json()["result"] == "1" and "execution_steps.outputs," in read(got)
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/runs?trigger=%00").json()["total"] == 0


def test_previews_of_a_person_are_worked_out_one_at_a_time_without_a_connection(world, monkeypatch):
    """A dozen slow ones of one account held every connection of the pool: all runs broke, the pages answered 503."""
    client, people, ids = world
    database = client.app.state.database
    flow = definition([node("m", "manualTrigger", "Start")], [])
    run_id = start(client, people["mia"], ids["Invoices"], flow)
    run_now(client, run_id)
    at_once, most, held, go = [0], [0], [], threading.Event()
    real, lock = expressions.default_engine.evaluate, threading.Lock()

    def slow(expression, given):
        with lock:
            at_once[0] += 1
            most[0] = max(most[0], at_once[0])
        go.wait(60)
        with lock:
            at_once[0] -= 1
        return real(expression, given)

    monkeypatch.setattr(expressions.default_engine, "evaluate", slow)
    answers = []

    def ask():
        with database.session() as db:
            try:
                answers.append(preview.preview(db, people["mia"], ids["Invoices"], value="{{ 1 + 1 }}", run_id=run_id,
                                               node_id="m")["result"])
                held.append(db.in_transaction())
            except service.Invalid as refused:
                answers.append(refused.problems[0].message)

    threads = [threading.Thread(target=ask) for _ in range(7)]
    for thread in threads:
        thread.start()
    until(lambda: len(answers) == 3, 60)
    time.sleep(0.2)  # a fourth would be one too many
    refused = list(answers)
    go.set()
    for thread in threads:
        thread.join(60)
    assert refused == [preview.TOO_MANY] * 3 and answers.count("2") == 4 and most[0] == 1
    assert held == [False] * 4 and preview._asking == {}


# --- odd values and many items ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("place", ["NaN", "Infinity", "1" + "0" * 400])
def test_a_place_no_canvas_has_is_refused(world, place):
    client, people, ids = world
    sign_in(client, people["mia"])
    flow = definition([node("m", "manualTrigger", "Start")], [])
    for content in (json.dumps({**flow, "notes": [{"id": "n", "text": "x", "position": ["HERE", 0]}]}),
                    json.dumps({**flow, "nodes": [{**flow["nodes"][0], "position": ["HERE", 0]}]})):
        body = '{"target": "uat", "base_version": 1, "definition": ' + content.replace('"HERE"', place) + "}"
        answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/save", content=body,
                             headers={**API, "Content-Type": "application/json"})
        assert answer.status_code == 422, answer.text


def test_a_step_s_time_grows_with_its_items_not_with_their_square():
    """Every parameter of every item had a new list of all the items' data: 8000 items took 5 s, 100 000 fourteen
    minutes."""
    step = nodes.REGISTRY["set"]
    items = [{"json": {"n": number}} for number in range(20_000)]
    given = StepContext(node=node("s", "set", "Set", fields(("a", "x"), ("b", "{{ json.n }}"))), step=step, items=items,
                        run=context(), steps={})
    began = time.monotonic()
    made = [step.run_item(given, index, one) for index, one in enumerate(items)]
    assert len(made) == 20_000 and time.monotonic() - began < 12 * slower()  # it took 33 s


def test_a_run_of_before_the_audit_shows_its_error(world):
    """Its values name the called workflow without its number: shown as they were."""
    client, people, ids = world
    with client.app.state.database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat", trigger_type="manualTrigger",
                             start_node_id="m", definition=definition([node("m", "manualTrigger", "Start")], []),
                             version_number=None, triggered_by=None)
        run.status, run.error_message, run.error_values = "error", "“{name}” has no version in UAT.", {"name": "Double"}
        db.add(ExecutionStep(execution_id=run.id, position=0, node_id="m", node_name="Start", node_type="manualTrigger",
                             status="error", started_at=utcnow(), finished_at=utcnow(), input=[], outputs={},
                             output_counts={}, outputs_shown={}, error={"message": "Broken", "values": None}))
        db.flush()
        shown = service.Errors(db, people["mia"])
        assert shown.text(db.get(Execution, run.id).error_message, run.error_values) == "“Double” has no version in UAT."
        assert shown.text("Broken", None) == "Broken" and shown.text(None, None) is None
