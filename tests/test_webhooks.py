# SPDX-License-Identifier: AGPL-3.0-or-later
"""Webhooks (design of runs, B3, B12; plan 13, Task 2): /webhook/{path} runs the production version
when production is on, /webhook-uat/{path} the UAT version when UAT is on; the item of the call,
its files, both answers, the caps and the queue's limit."""
from __future__ import annotations

import threading

import pytest
from sqlalchemy import func, select

from flowyard import workflow_versions, workflows
from flowyard.models import Execution, RunFile, WorkflowVersion
from flowyard.runs import start
from flowyard.web import call_bodies, webhooks
from tests._engine import definition, edge, fields, node
from tests._speed import slower

HOOK = node("w", "webhookTrigger", "Hook", {"path": "orders/new", "method": "POST", "respond": "immediately"})
FLOW = definition([HOOK, node("s", "set", "Set", fields(("seen", "{{ json.body.n }}")), 200)], [edge("w", "s")])


def flow(respond="immediately", second=None):
    hook = {**HOOK, "params": {**HOOK["params"], "respond": respond}}
    nodes = [hook, second or node("s", "set", "Set", fields(("seen", "{{ json.body.n }}")), 200)]
    return definition(nodes, [edge("w", nodes[1]["id"])])


def deploy(client, people, ids, definition_=FLOW, *, uat=True, production=True):
    for target in ("uat", "production"):
        with client.app.state.database.session() as db:
            newest = db.scalar(select(func.max(WorkflowVersion.number)).where(WorkflowVersion.workflow_id == ids["Invoices"]))
            workflow_versions.save(db, people["mia"], ids["Invoices"], target=target, base_version=newest,
                                   definition=definition_)
    with client.app.state.database.session() as db:
        workflows.switch(db, people["mia"], ids["Invoices"], uat=uat, production=production)


def runs(client):
    with client.app.state.database.session() as db:
        return db.scalars(select(Execution).order_by(Execution.id)).all()


def test_each_environment_runs_its_version_when_it_is_on(world):
    client, people, ids = world
    deploy(client, people, ids, uat=True, production=False)
    assert client.post("/webhook/orders/new", json={"n": 1}).status_code == 404  # production is off
    answer = client.post("/webhook-uat/orders/new", json={"n": 1})
    assert (answer.status_code, answer.json()) == (202, {"status": "accepted"})
    with client.app.state.database.session() as db:
        workflows.switch(db, people["mia"], ids["Invoices"], production=True)
    assert client.post("/webhook/Orders/New/", json={"n": 2}).status_code == 202  # the path as folded
    found = runs(client)
    assert [(run.environment, run.version_number, run.trigger_type, run.triggered_by) for run in found] == \
        [("uat", 2, "webhookTrigger", None), ("production", 2, "webhookTrigger", None)]
    assert client.post("/webhook/orders/other", json={}).status_code == 404
    assert client.get("/webhook/orders/new").status_code == 405


def test_the_item_holds_the_call_without_its_secrets(world):
    client, people, ids = world
    deploy(client, people, ids)
    client.post("/webhook/orders/new?a=1&a=2&b=x", json={"n": 5},
                headers={"Authorization": "Bearer theirs", "Cookie": "s=1", "Proxy-Authorization": "x", "X-Id": "9"})
    item = runs(client)[-1].start_items[0]["json"]
    assert item["body"] == {"n": 5} and item["query"] == {"a": ["1", "2"], "b": "x"}
    assert (item["method"], item["path"]) == ("POST", "orders/new")
    # the address it came to, as it came (the owner, 11. 12.: a public one or a cluster's own)
    assert item["url"] == "http://testserver/webhook/orders/new?a=1&a=2&b=x"
    assert item["headers"]["x-id"] == "9"
    assert not {"authorization", "cookie", "proxy-authorization"} & set(item["headers"])
    client.post("/webhook/orders/new", data={"n": "7", "m": "8"})
    assert runs(client)[-1].start_items[0]["json"]["body"] == {"n": "7", "m": "8"}
    client.post("/webhook/orders/new", content=b"plain words", headers={"Content-Type": "text/plain"})
    assert runs(client)[-1].start_items[0]["json"]["body"] == "plain words"
    answer = client.post("/webhook/orders/new", content=b"{not json", headers={"Content-Type": "application/json"})
    assert answer.status_code == 400
    assert "set-cookie" not in answer.headers


def test_the_files_of_a_form_go_to_binary(world):
    client, people, ids = world
    deploy(client, people, ids)
    answer = client.post("/webhook/orders/new", data={"n": "1"},
                         files={"invoice": ("faktura.pdf", b"%PDF-1.7 data", "application/pdf")})
    assert answer.status_code == 202
    item = runs(client)[-1].start_items[0]
    ref = item["binary"]["invoice"]
    assert (ref["name"], ref["mime"], ref["size"], item["json"]["body"]) == ("faktura.pdf", "application/pdf", 13,
                                                                            {"n": "1"})
    with client.app.state.files.open(runs(client)[-1].id, ref["id"]) as handle:
        assert handle.read() == b"%PDF-1.7 data"


def test_a_body_over_its_cap_is_refused_and_leaves_nothing(world, monkeypatch):
    """Review Focus 3: a chunked body over the cap and a file over the file cap."""
    client, people, ids = world
    deploy(client, people, ids)
    monkeypatch.setattr(call_bodies, "MAX_BODY", 1000)

    def chunks():
        for _ in range(20):
            yield b"x" * 100

    assert client.post("/webhook/orders/new", content=chunks(), headers={"Content-Type": "text/plain"}).status_code == 413
    with client.app.state.database.session() as db:
        from flowyard import instance_settings

        instance_settings.set(db, "runs.file_max_mb", "1")
    big = b"y" * (2**20 + 10)
    answer = client.post("/webhook/orders/new", files={"f": ("big.bin", big, "application/octet-stream")})
    assert answer.status_code == 413
    assert runs(client) == []
    with client.app.state.database.session() as db:
        assert db.scalar(select(func.count()).select_from(RunFile)) == 0
    assert [path for path in client.app.state.files.root.rglob("*") if path.is_file()] == []


def test_after_the_last_step_the_answer_is_its_first_item(make_client, client, world, monkeypatch):
    _client, people, ids = world
    deploy(client, people, ids, flow("after_last"))
    with_workers = make_client(workers=1)
    answer = with_workers.post("/webhook/orders/new", json={"n": 3})
    # Set fields keeps the call's fields and adds its own: the first item of the last step
    assert answer.status_code == 200 and answer.json()["seen"] == 3 and answer.json()["body"] == {"n": 3}
    deploy(client, people, ids, flow("after_last", node("s", "set", "Set", fields(("x", "{{ 1 / 0 }}")), 200)))
    answer = with_workers.post("/webhook/orders/new", json={"n": 3})
    assert (answer.status_code, answer.json()) == (500, {"error": "the workflow failed"})
    monkeypatch.setattr(webhooks, "WAIT_SECONDS", 0.0)
    assert with_workers.post("/webhook/orders/new", json={"n": 3}).status_code == 202


def test_a_full_queue_answers_429(world, monkeypatch):
    client, people, ids = world
    deploy(client, people, ids)
    monkeypatch.setattr(start, "MAX_QUEUED", 2)
    assert [client.post("/webhook/orders/new", json={}).status_code for _ in range(3)] == [202, 202, 429]


def test_two_calls_at_once_each_queue_their_run(world):
    """Review Focus 1."""
    client, people, ids = world
    deploy(client, people, ids)
    barrier, answers = threading.Barrier(2), []

    def call():
        barrier.wait()
        answers.append(client.post("/webhook/orders/new", json={"n": 1}).status_code)

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert answers == [202, 202] and len(runs(client)) == 2
    with client.app.state.database.session() as db:
        workflows.delete(db, people["mia"], ids["Invoices"])
    assert client.post("/webhook/orders/new", json={}).status_code == 404


# -- the review of plan 13 ------------------------------------------------------------------------
def test_a_form_is_capped_by_a_file_and_its_text_fields_by_the_body_cap(world, monkeypatch):
    """Review of plan 13, C1: the body of a form with files is counted against the cap of a file and
    MAX_BODY for its fields (not the files of a run), and its text fields together against MAX_BODY."""
    client, people, ids = world
    deploy(client, people, ids)
    with client.app.state.database.session() as db:
        from flowyard import instance_settings

        instance_settings.set(db, "runs.file_max_mb", "1")
    caps, original = [], call_bodies._limited
    monkeypatch.setattr(call_bodies, "_limited", lambda request, cap: caps.append(cap) or original(request, cap))
    assert client.post("/webhook/orders/new", files={"f": ("a.txt", b"a", "text/plain")}).status_code == 202
    assert caps == [2**20 + call_bodies.MAX_BODY]
    monkeypatch.setattr(call_bodies, "MAX_BODY", 1000)
    answer = client.post("/webhook/orders/new", data={"a": "x" * 600, "b": "y" * 600},
                         files={"f": ("a.txt", b"a", "text/plain")})
    assert (answer.status_code, len(runs(client))) == (413, 1)


def test_a_call_whose_workflow_went_to_the_trash_or_off_meanwhile_runs_nothing(world, monkeypatch):
    """Review of plan 13, I1: the body of a call comes in while its workflow goes to the trash or
    its environment is switched off; the call answers 404 and queues nothing."""
    client, people, ids = world
    deploy(client, people, ids)
    meanwhile(client, monkeypatch, lambda db: workflows.switch(db, people["mia"], ids["Invoices"], production=False))
    assert client.post("/webhook/orders/new", json={"n": 1}).status_code == 404
    meanwhile(client, monkeypatch, lambda db: workflows.delete(db, people["mia"], ids["Invoices"]))
    assert client.post("/webhook-uat/orders/new", json={"n": 1}).status_code == 404
    assert runs(client) == []


def meanwhile(client, monkeypatch, change):
    """`change(db)` happens once the body of the next call was read."""
    original = call_bodies.read

    async def slow(request, file_max):
        result = await original(request, file_max)
        monkeypatch.setattr(call_bodies, "read", original)
        with client.app.state.database.session() as db:
            change(db)
        return result

    monkeypatch.setattr(call_bodies, "read", slow)


@pytest.mark.parametrize("auth", ["none", "token"])
def test_a_call_that_comes_while_a_version_is_saved_runs_the_new_one(world, monkeypatch, auth):
    """Audit of 24. 12.: it got 404 and was lost, though the address was on all the time."""
    client, people, ids = world
    deploy(client, people, ids)
    newer = flow(second=node("s", "set", "Set", fields(("seen", "by the new one")), 200))
    newer["nodes"][0]["params"]["auth"] = auth
    meanwhile(client, monkeypatch, lambda db: workflow_versions.save(
        db, people["mia"], ids["Invoices"], target="production", base_version=2, definition=newer))
    answer = client.post("/webhook/orders/new", json={"n": 1})
    if auth == "none":
        assert answer.status_code == 202 and [run.version_number for run in runs(client)] == [3]
    else:  # the new version wants a proof the call has not
        assert answer.status_code == 404 and runs(client) == []


def test_a_refused_second_file_leaves_no_file_behind(world):
    """Review of plan 13, I2: the first file of a call whose second one is over the cap is removed."""
    client, people, ids = world
    deploy(client, people, ids)
    with client.app.state.database.session() as db:
        from flowyard import instance_settings

        instance_settings.set(db, "runs.file_max_mb", "1")
    answer = client.post("/webhook/orders/new", files=[("a", ("a.txt", b"first file", "text/plain")),
                                                      ("b", ("b.bin", b"y" * (3 * 2**19), "application/octet-stream"))])
    assert (answer.status_code, runs(client)) == (413, [])
    assert [path for path in client.app.state.files.root.rglob("*") if path.is_file()] == []


def test_the_answer_after_the_last_step_is_of_the_branch_that_ran(world, make_client):
    """Review of plan 13, I3: the step last in order may be of a branch that got nothing."""
    client, people, ids = world
    hook = {**HOOK, "params": {**HOOK["params"], "respond": "after_last"}}
    check = node("c", "if", "Big?", {"conditions": [{"left": "{{ json.body.n }}", "operator": "equals",
                                                     "right": "3"}]}, 200)
    flow_ = definition([hook, check, node("a", "set", "Yes", fields(("answer", "big")), 400, 0),
                        node("b", "set", "No", fields(("answer", "small")), 400, 200)],
                       [edge("w", "c"), edge("c", "a", "true"), edge("c", "b", "false")])
    deploy(client, people, ids, flow_)
    with_workers = make_client(workers=1)
    assert with_workers.post("/webhook/orders/new", json={"n": 3}).json()["answer"] == "big"
    assert with_workers.post("/webhook/orders/new", json={"n": 4}).json()["answer"] == "small"


def test_calls_at_once_never_pass_the_cap_of_queued_runs(world, monkeypatch):
    """Review of plan 13, M1."""
    client, people, ids = world
    deploy(client, people, ids)
    monkeypatch.setattr(start, "MAX_QUEUED", 5)
    barrier, answers = threading.Barrier(12), []

    def call():
        barrier.wait()
        answers.append(client.post("/webhook/orders/new", json={"n": 1}).status_code)

    threads = [threading.Thread(target=call) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert sorted(answers) == [202] * 5 + [429] * 7 and len(runs(client)) == 5


def test_the_wait_for_the_last_step_is_timed(world, monkeypatch):
    """Review of plan 13, M7: the wait is timed by the clock, not counted in steps of its sleep."""
    import time

    client, people, ids = world
    deploy(client, people, ids, flow("after_last"))
    looks = []

    def slow_look(database, execution_id, give_up):
        looks.append(1)
        time.sleep(0.3)
        return None

    monkeypatch.setattr(webhooks, "_answered", slow_look)
    monkeypatch.setattr(webhooks, "WAIT_SECONDS", 1.0)
    began = time.monotonic()
    assert client.post("/webhook/orders/new", json={"n": 1}).status_code == 202
    # the looks say it is timed by the clock (by steps of the sleep there would be ten); the time only catches a hang:
    # 2 s failed on a loaded machine (GitHub's runner, 8. 12.: it stopped release 1.0.1)
    assert time.monotonic() - began < 6.0 * slower() and len(looks) <= 4


@pytest.mark.parametrize("body", [b'{"n": NaN}', b'{"n": Infinity}', b"[" * 100_000 + b"]" * 100_000])
def test_odd_json_is_refused_as_no_json(world, body):
    """Review of plan 13, M10."""
    client, people, ids = world
    deploy(client, people, ids)
    answer = client.post("/webhook/orders/new", content=body, headers={"Content-Type": "application/json"})
    assert (answer.status_code, answer.json()) == (400, {"error": "the body is no JSON"})
    assert runs(client) == []
