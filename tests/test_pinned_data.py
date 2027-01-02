# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 30, Task 4 (the owner, 3. 12.): pinned data, the editor's only: a run of the editor's content may carry a
step's output pinned in the page; that step gives it instead of running, and the steps that lead only to pinned
ones do not run either. Such a run is a debug run; a saved version's run, or production's, takes no pins."""
from __future__ import annotations

import dataclasses
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from flowyard.models import Approval, Execution, ExecutionStep, RunFile, WebhookTest, utcnow
from flowyard.nodes.services import notify
from flowyard.projects import Invalid
from flowyard.runs import approvals, workers
from tests._engine import definition, edge, fields, node
from tests._world import API, set_role, sign_in
from tests.test_run_to_a_step import run_now, start

FLOW = definition([node("m", "manualTrigger", "Start"),
                   node("h", "httpRequest", "Call", {"url": "http://192.0.2.1/never"}, 200),
                   node("s", "set", "Use", fields(("seen", "{{ json.x }}")), 400),
                   node("c", "set", "Side", fields(("z", "3")), 200, 200)],
                  [edge("m", "h"), edge("h", "s"), edge("m", "c")])
PINNED = {"h": {"main": [{"json": {"x": 7}}]}}


def test_a_pinned_step_gives_its_data_and_what_leads_only_to_it_does_not_run(world):
    client, people, ids = world
    run_id = start(client, people["mia"], ids["Invoices"], FLOW, pinned=PINNED)
    status, steps = run_now(client, run_id)
    assert status == "success"
    assert steps["h"] == (True, {"main": [{"json": {"x": 7}}]})  # pinned: taken, not run
    assert steps["s"][1]["main"][0]["json"]["seen"] in (7, "7") and not steps["s"][0]
    assert not steps["c"][0]  # the start still runs: it leads to a step that is no pin's (Side)
    with client.app.state.database.session() as db:
        assert db.get(Execution, run_id).debug  # listed nowhere (plan 26)


def test_a_start_that_leads_only_to_pins_does_not_run():
    from flowyard.runs import beside_pins

    flow = definition([node("m", "manualTrigger", "Start"), node("h", "httpRequest", "Call", {}, 200),
                       node("s", "set", "Use", fields(("x", "1")), 400)], [edge("m", "h"), edge("h", "s")])
    assert beside_pins.leading_only_to(flow["edges"], {"h"}, set()) == {"m"}


@pytest.mark.parametrize(("pins", "values"), [
    ({"gone": {"main": []}}, {}),                         # no such step
    ({"h": {"main": "not items"}}, {}),                   # no list of items
    (PINNED, {"environment": "production"}),             # never production's
])  # an output the step has no more is left out, not refused (review of plans 74-75, I2; test_switch_cases)
def test_pins_that_do_not_hold_are_refused(world, pins, values):
    client, people, ids = world
    with pytest.raises(Invalid):
        start(client, people["mia"], ids["Invoices"], FLOW, pinned=pins, **values)


def test_the_api_takes_pins_with_the_editor_s_content(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/runs", headers=API,
                         json={"definition": FLOW, "pinned": PINNED})
    assert answer.status_code == 202
    with client.app.state.database.session() as db:
        run = db.scalar(select(Execution).order_by(Execution.id.desc()))
        assert run.debug and run.reused["h"]["outputs"] == PINNED["h"]


def test_run_to_a_step_before_a_pinned_one_runs_that_step(world):
    """Review I2: Start → A → Call (pinned) → Use: Run to A runs Start and A; a pin after them skips nothing."""
    client, people, ids = world
    chain = definition([node("m", "manualTrigger", "Start"), node("a", "set", "A", fields(("x", "1")), 200),
                        node("h", "httpRequest", "Call", {"url": "http://192.0.2.1/never"}, 400),
                        node("s", "set", "Use", fields(("y", "2")), 600)],
                       [edge("m", "a"), edge("a", "h"), edge("h", "s")])
    for before in (False, True):
        run_id = start(client, people["mia"], ids["Invoices"], chain, stop_at="a", stop_before=before, pinned=PINNED)
        status, steps = run_now(client, run_id)
        assert status == "success" and not steps["m"][0], (before, steps)
        if not before:
            assert not steps["a"][0] and steps["a"][1]["main"][0]["json"]["x"] in (1, "1")


def test_a_pinned_step_turned_off_gives_its_pinned_data(world):
    """Review of 4. 12., minor 6: a pin is the editor's own choice for that step; it wins over Off."""
    client, people, ids = world
    flow = {**FLOW, "nodes": [{**one, "settings": {"disabled": True}} if one["id"] == "h" else one
                              for one in FLOW["nodes"]]}
    run_id = start(client, people["mia"], ids["Invoices"], flow, pinned=PINNED)
    status, steps = run_now(client, run_id)
    assert status == "success" and steps["h"] == (True, {"main": [{"json": {"x": 7}}]})


# --- the starts that wait for a call (the owner, 31. 12. 2026: "it seems not with every start can data of an earlier run be pinned") ------
ASKED = {"path": "ask", "title": "Ask", "description": "", "fields": [{"kind": "text", "label": "Who", "name": "who", "required": True, "hint": "", "options": []}]}
STARTS = {"webhookTrigger": {"path": "hook/test", "method": "POST"}, "formTrigger": ASKED}


def called(kind="webhookTrigger"):
    return definition([node("w", kind, "Start", STARTS[kind]), node("h", "httpRequest", "Call", {"url": "http://192.0.2.1/never"}, 200),
                       node("s", "set", "Use", fields(("seen", "{{ json.x }}")), 400), node("c", "set", "Side", fields(("came", "{{ json }}")), 200, 200)],
                      [edge("w", "h"), edge("h", "s"), edge("w", "c")])


def pin(client, workflow_id, **pinned):
    for node_id, outputs in pinned.items():
        assert client.put(f"/api/v1/workflows/{workflow_id}/pins/{node_id}", json={"outputs": outputs}, headers=API).status_code == 200


def listen(client, workflow_id, content, **more):
    return client.post(f"/api/v1/workflows/{workflow_id}/test-webhook", json={"node_id": "w", "definition": content, **more}, headers=API)


def called_run(client, workflow_id, content, meanwhile=lambda: None, **more):
    """The run that a call starts while somebody listens with the content; `meanwhile`: what happens before the call."""
    assert listen(client, workflow_id, content, **more).status_code == 200
    meanwhile()
    assert client.post("/webhook-test/hook/test", json={"n": 5}).status_code == 202
    return newest(client)


def newest(client):
    with client.app.state.database.session() as db:
        run = db.scalar(select(Execution).order_by(Execution.id.desc()))
        return run and SimpleNamespace(**{name: getattr(run, name) for name in ("id", "debug", "reused", "start_items", "version_number")})


@pytest.mark.parametrize("kind", STARTS)
def test_a_start_that_waits_for_a_call_gives_its_pinned_data(world, kind):
    client, people, ids = world
    run_id = start(client, people["mia"], ids["Invoices"], called(kind), pinned={**PINNED, "w": {"main": [{"json": {"of": "an earlier run"}}]}})
    status, steps = run_now(client, run_id)
    assert status == "success" and steps["w"] == (True, {"main": [{"json": {"of": "an earlier run"}}]})
    assert "an earlier run" in str(steps["c"][1]) and steps["s"][1]["main"][0]["json"]["seen"] in (7, "7")


@pytest.mark.parametrize("kind", STARTS)
@pytest.mark.parametrize("stop_at", [None, "c"])
def test_such_a_start_with_nothing_to_take_asks_for_a_call(world, kind, stop_at):
    """A Form start gave an empty item instead: Run to a step behind it ran with a form that nobody had filled in."""
    client, people, ids = world
    with pytest.raises(Invalid) as refused:
        start(client, people["mia"], ids["Invoices"], called(kind), stop_at=stop_at, pinned=PINNED)
    assert [problem.field for problem in refused.value.problems] == ["webhook_call"]  # the editor listens then


@pytest.mark.parametrize("stop_at", [None, "c"])
def test_a_form_waits_for_one_who_may_only_run_it_too(world, stop_at):
    """Their content is not taken, the UAT version runs: with a form that nobody had filled in."""
    from tests.test_webhooks import deploy

    client, people, ids = world
    deploy(client, people, ids, called("formTrigger"))
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    with pytest.raises(Invalid) as refused:
        start(client, people["otto"], ids["Invoices"], called("formTrigger"), stop_at=stop_at)
    assert [problem.field for problem in refused.value.problems] == ["webhook_call"]
    status, steps = run_now(client, start(client, people["otto"], ids["Invoices"], None))  # by the API, without any content, it runs as it always did
    assert status in ("success", "error") and steps["w"][1] == {"main": [{"json": {}}]}


def test_a_whole_run_waits_for_the_call_that_only_pinned_steps_come_after(world):
    """The start was left out as what leads only to pinned steps, and a step after them wrote to nobody (review of plan 99)."""
    client, people, ids = world
    flow = definition([node("w", "formTrigger", "Order", ASKED), node("h", "set", "Price", fields(("eur", "9")), 200),
                       node("s", "set", "Letter", fields(("to", "{{ steps['Order'][0].who }}")), 400), node("n", "set", "Note", fields(("a", "b")), 400, 200)],
                      [edge("w", "h"), edge("h", "s"), edge("h", "n")])
    for stop_at in (None, "s"):
        with pytest.raises(Invalid) as refused:
            start(client, people["mia"], ids["Invoices"], flow, stop_at=stop_at, pinned=PINNED)
        assert [problem.field for problem in refused.value.problems] == ["webhook_call"], stop_at
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], flow, stop_at="n", pinned=PINNED))
    assert status == "success" and steps["n"][1]["main"][0]["json"]["a"] == "b"  # a run to a step that needs nothing of the start


def test_a_step_that_a_later_one_reads_by_its_name_runs_before_pinned_ones(world):
    """Start -> Customer -> Price (pinned) -> Letter with steps['Customer']: it was written to nobody, and nobody was told (review of plan 99)."""
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), node("a", "set", "Customer", fields(("who", "Ada")), 200),
                       node("b", "set", "Discount", fields(("percent", "5")), 400), node("h", "set", "Price", fields(("eur", "9")), 600),
                       node("s", "set", "Letter", fields(("to", "{{ steps['Customer'][0].who }}")), 800), node("z", "set", "Later", fields(("of", "{{ steps.Discount }}")), 1000)],
                      [edge("m", "a"), edge("a", "b"), edge("b", "h"), edge("h", "s"), edge("s", "z")])
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], flow, stop_at="s", pinned=PINNED))
    assert status == "success" and steps["s"][1]["main"][0]["json"]["to"] == "Ada" and not steps["a"][0]
    assert steps["b"][0]  # read only by a step after the one the run stops at: it need not run
    flow["edges"][-1]["disabled"] = True
    flow["nodes"][4]["params"] = fields(("to", "{{ steps['Discount'][0].percent }}"))
    flow["nodes"][5]["params"] = fields(("of", "{{ steps['Customer'] }}"))
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], flow, pinned=PINNED))
    assert status == "success" and steps["s"][1]["main"][0]["json"]["to"] == "5" and not any((steps["z"][1] or {}).values())  # nothing comes by a connection turned off
    assert not steps["a"][0] and not steps["b"][0]  # Discount is read, and Customer leads to it
    flow["nodes"][4]["params"] = fields(("to", "nobody"))
    assert run_now(client, start(client, people["mia"], ids["Invoices"], flow, pinned=PINNED))[1]["a"][0]


@pytest.mark.parametrize(("off", "stop_at", "stop_before", "is_read"), [
    (None, None, False, True), ("s", None, False, False), ("c", None, False, False),
    (None, "s", False, True), (None, "s", True, False), (None, "f", False, False)])
def test_a_step_that_one_in_a_package_reads_runs_too(world, off, stop_at, stop_before, is_read):
    """Start -> Customer -> Price (pinned) -> Call; in the package: In -> First -> Letter, which reads the customer, -> Out. Turned off (`off`), behind the step
    that the run stops at, or itself the one it stops before, Letter reads nothing, and Customer need not run."""
    from tests.test_packages import in_package

    client, people, ids = world
    flow = {**definition([node("m", "manualTrigger", "Start"), node("a", "set", "Customer", fields(("who", "Ada")), 200), node("h", "set", "Price", fields(("eur", "9")), 400),
                          node("c", "runPackage", "Call", {"package": "p"}, 600), in_package(node("i", "packageInput", "In"), "p"),
                          in_package(node("f", "set", "First", fields(("one", "1")), 200), "p"),
                          in_package(node("s", "set", "Letter", fields(("to", "{{ steps['Customer'][0].who }}")), 400), "p"), in_package(node("o", "packageOutput", "Out", None, 600), "p")],
                         [edge("m", "a"), edge("a", "h"), edge("h", "c"), edge("i", "f"), edge("f", "s"), edge("s", "o")]), "packages": [{"id": "p", "name": "P"}]}
    flow["nodes"] = [{**one, "settings": {"disabled": True}} if one["id"] == off else one for one in flow["nodes"]]
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], flow, pinned=PINNED, stop_at=stop_at, stop_before=stop_before))
    assert status == "success" and steps["a"][0] is not is_read  # taken: as what leads only to a pinned step, it did not run
    if is_read:
        assert steps["s"][1]["main"][0]["json"]["to"] == "Ada"


def test_a_call_runs_no_pinned_step(world):
    """It called the service for real, though the step was marked as pinned."""
    client, people, ids = world
    sign_in(client, people["mia"])
    run = called_run(client, ids["Invoices"], called(), pinned={**PINNED, "w": {"main": [{"json": {"of": "an earlier run"}}]}})
    assert run.debug and set(run.reused) == {"h"} and run.start_items[0]["json"]["body"] == {"n": 5}  # what came is the start's, whatever is pinned
    status, steps = run_now(client, run.id)
    assert status == "success" and steps["h"] == (True, {"main": [{"json": {"x": 7}}]}) and not steps["w"][0]
    assert steps["s"][1]["main"][0]["json"]["seen"] in (7, "7") and "'n': 5" in str(steps["c"][1]).replace('"', "'")


def test_a_call_takes_the_pins_of_its_listener_s_page_and_no_other(world):
    """It took those of the server as the call came: another editor's data, pinned while she listened, went through the listener's credentials (review of plan 99)."""
    client, people, ids = world
    sign_in(client, people["mia"])
    theirs = {"main": [{"json": {"x": "of another editor"}}]}
    assert called_run(client, ids["Invoices"], called(), lambda: pin(client, ids["Invoices"], h=theirs), pinned=PINNED).reused["h"]["outputs"] == PINNED["h"]
    with client.app.state.database.session() as db:
        assert db.scalar(select(WebhookTest.reused)) is None  # the run has them: they are kept nowhere else
    run = called_run(client, ids["Invoices"], called())  # the page shows none: a saved version, an editor of before
    assert run.reused is None and not run.debug


def test_what_a_call_would_take_is_checked_as_one_listens(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    refused = listen(client, ids["Invoices"], called(), pinned={"gone": {"main": []}})
    assert refused.status_code == 422 and refused.json()["problems"][0]["field"] == "pinned"


@pytest.mark.parametrize(("pinned", "answer"), [({}, (201, {"order": 5})), ({"s": {"main": [{"json": {"sent": 1}}]}}, (201, {"order": 5})),
                                                 ({"r": {"main": [{"json": {"given": 2}}]}}, (200, {"given": 2, "sent": "yes"}))])
def test_the_caller_is_answered_beside_pinned_steps(world, make_client, pinned, answer):
    """Respond to webhook before a pinned step was left out, or pinned itself: the caller waited for it and got an error (review of plan 99)."""
    client, people, ids = world
    sign_in(client, people["mia"])
    flow = definition([node("w", "webhookTrigger", "Start", {**STARTS["webhookTrigger"], "respond": "respond_step"}),
                       node("r", "respondToWebhook", "Answer", {"code": 201, "body": "json", "json": {"order": "{{ json.body.n }}"}}, 200),
                       node("s", "set", "Mail", fields(("sent", "yes")), 400)], [edge("w", "r"), edge("r", "s")])
    assert listen(client, ids["Invoices"], flow, pinned=pinned).status_code == 200
    came = make_client(workers=1).post("/webhook-test/hook/test", json={"n": 5})
    assert (came.status_code, came.json()) == answer


@pytest.mark.parametrize("pinned", [{}, {"c": {"main": [{"json": {"x": 1}}]}}])
def test_an_approval_in_a_call_s_run_is_asked_for_real_beside_pinned_data(world, pinned):
    """It approved itself, as in a run to a step: one pin anywhere, and the order was paid with nobody asked (review of plan 99)."""
    client, people, ids = world
    sign_in(client, people["mia"])
    flow = definition([node("w", "webhookTrigger", "Start", STARTS["webhookTrigger"]), node("c", "set", "Side", fields(("x", "1")), 200, 200),
                       node("a", "approval", "The boss agrees", {"channels": "email", "title": "Pay?", "text": "5", "email_to": "boss@example.com"}, 200),
                       node("p", "set", "Pay", fields(("paid", "yes")), 400)], [edge("w", "a"), edge("a", "p", "approved"), edge("w", "c")])
    run = called_run(client, ids["Invoices"], flow, pinned=pinned)
    _status, steps = run_now(client, run.id)
    assert run.debug is bool(pinned) and "p" not in steps  # no credential to send it with: the step says so, and nothing is paid
    if pinned:  # Run beside pinned data, and a run to a step, give the answer for debugging
        by_hand = {**pinned, "w": {"main": [{"json": {}}]}}
        assert "p" in run_now(client, start(client, people["mia"], ids["Invoices"], flow, pinned=by_hand))[1]


def test_a_turned_off_answer_answers_nobody_beside_pinned_data_too(world, make_client):
    """It leads only to a pinned step: the caller is told that nobody answers, as in production."""
    client, people, ids = world
    sign_in(client, people["mia"])
    flow = definition([node("w", "webhookTrigger", "Start", {**STARTS["webhookTrigger"], "respond": "respond_step"}), node("a", "set", "Asked", fields(("x", "1")), 200),
                       {**node("r", "respondToWebhook", "Answer", {}, 400), "settings": {"disabled": True}}, node("s", "set", "Mail", fields(("sent", "yes")), 600)],
                      [edge("w", "a"), edge("a", "r"), edge("r", "s")])
    assert listen(client, ids["Invoices"], flow, pinned={"s": {"main": [{"json": {"sent": 1}}]}}).status_code == 200
    came = make_client(workers=1).post("/webhook-test/hook/test", json={"n": 5})
    assert (came.status_code, came.json()) == (500, {"error": "no_answer"})


def goes_on(client, run_id):
    """Run a queued run here, as a worker of a server with an address of its own would; its status and {step: (taken, outputs)}."""
    with client.app.state.database.session() as db:
        run = db.get(Execution, run_id)
        run.status, run.started_at, run.worker_id, run.lease_until = "running", utcnow(), "w", utcnow() + timedelta(minutes=5)
    settings = dataclasses.replace(client.app.state.settings, public_origin="http://flow.example")
    workers.Workers(client.app.state.database, settings, client.app.state.files, count=0)._execute(run_id, "w")
    with client.app.state.database.session() as db:
        steps = db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run_id)).all()
        return db.get(Execution, run_id).status, {step.node_id: (step.reused, step.outputs) for step in steps}


def test_what_is_pinned_behind_an_approval_stays_pinned_after_the_answer(world, monkeypatch):
    """A call's run asks for real and waits; woken it went on without its pins, and the card was charged."""
    client, people, ids = world
    monkeypatch.setitem(notify.SENDERS, "ntfy", lambda _ctx, _title, _text: None)
    sign_in(client, people["mia"])
    made = start(client, people["mia"], ids["Invoices"], definition([node("m", "manualTrigger", "Start"), node("f", "toFile", "List", {"into": "list", "format": "csv"}, 200)],
                                                                     [edge("m", "f")]))
    assert run_now(client, made)[0] == "success"
    a_file = client.get(f"/api/v1/runs/{made}/steps/f", headers=API).json()["outputs"]
    flow = definition([node("w", "webhookTrigger", "Start", STARTS["webhookTrigger"]),
                       node("a", "approval", "The boss agrees", {"channels": "ntfy", "title": "Pay?", "text": "5"}, 200), node("b", "set", "Before", fields(("x", "1")), 400),
                       node("c", "toFile", "Charge the card", {"into": "list", "format": "csv"}, 600), node("z", "set", "Thank", fields(("for", "{{ json.x }}")), 800),
                       node("n", "set", "Refused", fields(("no", "1")), 400, 200)],
                      [edge("w", "a"), edge("a", "b", "approved"), edge("b", "c"), edge("c", "z"), edge("a", "n", "rejected")])
    run = called_run(client, ids["Invoices"], flow, pinned={"c": a_file})
    assert goes_on(client, run.id)[0] == "waiting"
    with client.app.state.database.session() as db:
        request = db.scalar(select(Approval).where(Approval.execution_id == run.id))
        assert approvals.answer(db, request.id, answer="approved", by="the boss", comment=None, now=utcnow())
    status, steps = goes_on(client, run.id)
    assert status == "success" and steps["c"][0] and not steps["b"][0] and not steps["z"][0]
    with client.app.state.database.session() as db:  # one copy of the file, this run's own, which the step behind it has
        [mine] = db.scalars(select(RunFile.id).where(RunFile.execution_id == run.id))
        assert mine == steps["c"][1]["main"][0]["binary"]["list"]["id"] == steps["z"][1]["main"][0]["binary"]["list"]["id"]


def test_a_call_without_pins_runs_as_before(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    run = called_run(client, ids["Invoices"], called())
    assert run.reused is None and not run.debug


def test_one_who_may_only_run_it_takes_no_pins_with_a_call(world):
    """They listen with the UAT version, which runs as it was saved."""
    from tests.test_webhooks import deploy

    client, people, ids = world
    deploy(client, people, ids, called())
    sign_in(client, people["mia"])
    pin(client, ids["Invoices"], h=PINNED["h"])
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    sign_in(client, people["otto"])
    assert listen(client, ids["Invoices"], called(), pinned=PINNED).status_code == 422
    run = called_run(client, ids["Invoices"], called())
    assert run.version_number is not None and run.reused is None and not run.debug


# --- a run to a step beside pinned data (review of plan 99) ------------------------------------------------------------------------------
def last_and_next(client, people, ids, flow, pinned_of):
    """A run to the step Letter, then the next one with the data of the first and with what `pinned_of` (the run) pins."""
    first = start(client, people["mia"], ids["Invoices"], flow, stop_at="s")
    assert run_now(client, first)[0] == "success"
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], flow, stop_at="s", reuse_run=first, pinned=pinned_of(first)))
    assert status == "success"
    return steps


def letter(first):
    return definition([node("m", "manualTrigger", "Start"), first, node("b", "set", "Shape", fields(("shaped", "{{ json.who }}!")), 400),
                       node("s", "set", "Letter", fields(("z", "1")), 600)], [edge("m", "a"), edge("a", "b"), edge("b", "s")])


def test_what_comes_after_other_pinned_data_runs_again(world):
    """An earlier run's Customer pinned: the next run to Letter took Shape of the last one, made of another customer, and said nothing."""
    client, people, ids = world
    flow = letter(node("a", "set", "Customer", fields(("who", "of the last run")), 200))
    steps = last_and_next(client, people, ids, flow, lambda _run: {"a": {"main": [{"json": {"who": "of an earlier run"}}]}})
    assert steps["s"][1]["main"][0]["json"]["shaped"] == "of an earlier run!" and not steps["b"][0]
    steps = last_and_next(client, people, ids, flow, lambda _run: {"a": {"main": [{"json": {"who": "of the last run"}}]}})
    assert steps["b"][0]  # pinned to what the last run gave: what came after it holds
    flow = letter(node("a", "set", "Customer", fields(("who", "{{ 1 }}")), 200))  # to Python 1 is True
    assert not last_and_next(client, people, ids, flow, lambda _run: {"a": {"main": [{"json": {"who": True}}]}})["b"][0]


def test_a_pinned_file_of_the_last_run_changes_nothing_after_it(world):
    """What the page knows of a file, when somebody worked with it, makes it no other file."""
    client, people, ids = world
    sign_in(client, people["mia"])
    flow = letter(node("a", "toFile", "Customer", {"into": "list", "file_name": "list.csv", "format": "csv"}, 200))

    def as_the_page_has_it(run):
        outputs = client.get(f"/api/v1/runs/{run}/steps/a", headers=API).json()["outputs"]
        assert "last_used_at" in outputs["main"][0]["binary"]["list"]
        return {"a": outputs}

    assert last_and_next(client, people, ids, flow, as_the_page_has_it)["b"][0]
