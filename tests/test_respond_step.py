# SPDX-License-Identifier: AGPL-3.0-or-later
"""Respond to webhook (spec 2026-11-29-flowyard-more-steps-design.md; plan 18, Task 6): the step gives
the call of a Webhook step whose Answer is "When Respond to webhook answers" its code, body and
headers; only the first answers; a run that ends without one is 500; in any other run it passes its
items on."""
from __future__ import annotations

from flowyard.engine import walk
from tests._engine import context, definition, edge, node
from tests.test_webhooks import deploy, world  # noqa: F401 - the fixture

FIRST = [{"json": {"body": {"n": 5}, "query": {}, "headers": {}, "method": "POST", "path": "orders/new"}}]


def _respond(params, answers, first=FIRST):
    flow = definition([node("w", "webhookTrigger", "Hook", {"path": "orders/new", "respond": "respond_step"}),
                       node("r", "respondToWebhook", "Answer", params, 200)], [edge("w", "r")])
    records = []
    outcome = walk.run(flow, start_node_id="w", first_items=first, context=context(respond=answers.append),
                       on_step=records.append)
    return outcome, records


def test_the_answer_s_code_body_and_headers():
    answers = []
    headers = [{"name": "X-Order", "value": "{{ json.body.n }}"}, {"name": "Set-Cookie", "value": "a=b"},
               {"name": "content-length", "value": "1"}, {"name": "Content-Security-Policy", "value": "none"}]
    outcome, records = _respond({"code": 201, "body": "first_item", "headers": headers}, answers)
    assert outcome.status == "success" and records[-1].outputs["main"] == FIRST  # its items go on
    assert answers == [{"code": 201, "headers": [["X-Order", "5"]], "kind": "json", "body": FIRST[0]["json"]}]


def test_every_kind_of_body():
    def body(params):
        answers = []
        _respond({"code": 200, **params}, answers, first=[{"json": {"a": 1}}, {"json": {"a": 2}}])
        return answers[0]["kind"], answers[0]["body"]

    assert body({"body": "all_items"}) == ("json", [{"a": 1}, {"a": 2}])
    assert body({"body": "text", "text": "a={{ json.a }}"}) == ("text", "a=1")
    assert body({"body": "json", "json": {"ok": True}}) == ("json", {"ok": True})
    assert body({"body": "empty"}) == ("empty", None)


def test_a_code_out_of_range_and_an_answer_over_1_mb_fail_the_step():
    outcome, _ = _respond({"code": 600, "body": "empty"}, [])
    assert (outcome.status, outcome.error_message) == ("error", "The answer's code is 200 to 599.")
    big = [{"json": {"x": "y" * (1024 * 1024)}}]
    outcome, _ = _respond({"code": 200, "body": "first_item"}, [], first=big)
    assert (outcome.status, outcome.error_message) == ("error", "The answer is larger than 1 MB.")


def test_in_a_run_no_webhook_waits_for_it_passes_its_items_on():
    flow = definition([node("m", "manualTrigger", "Start"), node("r", "respondToWebhook", "Answer", {"body": "empty"}, 200)],
                      [edge("m", "r")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"a": 1}}], context=context(),
                       on_step=records.append)
    assert outcome.status == "success" and records[-1].outputs["main"] == [{"json": {"a": 1}}]


def _hook_flow(*steps, edges):
    hook = node("w", "webhookTrigger", "Hook", {"path": "orders/new", "method": "POST", "respond": "respond_step"})
    return definition([hook, *steps], edges)


def test_the_call_gets_the_first_answer(world, make_client):  # noqa: F811
    client, people, ids = world
    first = node("r", "respondToWebhook", "First", {"code": 201, "body": "json", "json": {"ok": "{{ json.body.n }}"},
                                                     "headers": [{"name": "X-Order", "value": "{{ json.body.n }}"}]}, 200)
    second = node("s", "respondToWebhook", "Second", {"code": 202, "body": "text", "text": "late"}, 400)
    deploy(client, people, ids, _hook_flow(first, second, edges=[edge("w", "r"), edge("r", "s")]))
    answer = make_client(workers=1).post("/webhook/orders/new", json={"n": 3})
    assert (answer.status_code, answer.json(), answer.headers.get("x-order")) == (201, {"ok": 3}, "3")


def test_a_text_answer_and_a_run_that_ends_without_one(world, make_client):  # noqa: F811
    client, people, ids = world
    text = node("r", "respondToWebhook", "Text", {"code": 200, "body": "text", "text": "n={{ json.body.n }}"}, 200)
    deploy(client, people, ids, _hook_flow(text, edges=[edge("w", "r")]))
    with_workers = make_client(workers=1)
    answer = with_workers.post("/webhook/orders/new", json={"n": 4})
    assert (answer.status_code, answer.text, answer.headers["content-type"].split(";")[0]) == (200, "n=4", "text/plain")
    # Respond to webhook only on a branch the call does not take: the run ends without an answer
    big = node("i", "if", "Big?", {"conditions": [{"left": "{{ json.body.n }}", "operator": "greater", "right": "100"}]}, 200)
    away = node("r", "respondToWebhook", "Answer", {"code": 200, "body": "empty"}, 400)
    deploy(client, people, ids, _hook_flow(big, away, node("x", "noOp", "Nothing", None, 400, 200),
                                           edges=[edge("w", "i"), edge("i", "r", "true"), edge("i", "x", "false")]))
    answer = with_workers.post("/webhook/orders/new", json={"n": 4})
    assert (answer.status_code, answer.json()) == (500, {"error": "no_answer"})


# -- the review of plan 18 ---------------------------------------------------------------------------------
def test_every_webhook_answer_is_sandboxed_whatever_type_it_says(world, make_client):  # noqa: F811
    """C1: an answer that says it is HTML or JavaScript runs nothing in Flowyard's origin."""
    client, people, ids = world
    page = node("r", "respondToWebhook", "Page", {"code": 200, "body": "text", "text": "<script>alert(1)</script>",
                                                  "headers": [{"name": "Content-Type", "value": "text/html"},
                                                              {"name": "Clear-Site-Data", "value": '"*"'}]}, 200)
    deploy(client, people, ids, _hook_flow(page, edges=[edge("w", "r")]))
    answer = make_client(workers=1).post("/webhook/orders/new", json={})
    assert answer.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert answer.headers["x-content-type-options"] == "nosniff" and "clear-site-data" not in answer.headers
    assert client.post("/webhook/nobody/here", json={}).headers["content-security-policy"] == "default-src 'none'; sandbox"


def test_header_values_a_server_cannot_send_are_dropped_or_trimmed():
    """I3: not Latin-1, control characters; spaces at the ends are trimmed."""
    answers = []
    headers = [{"name": "X-Thanks", "value": "Děkujeme"}, {"name": "X-Space", "value": " abc "},
               {"name": "X-Tab", "value": "a\tb"}, {"name": "X-Control", "value": "a\x0bb"}]
    _respond({"code": 200, "body": "empty", "headers": headers}, answers)
    assert answers[0]["headers"] == [["X-Space", "abc"], ["X-Tab", "a\tb"]]


def test_the_code_is_200_to_599_and_204_or_304_have_no_body():
    """M1: a 1xx cannot be the final answer; 204 and 304 carry no body."""
    outcome, _ = _respond({"code": 101, "body": "empty"}, [])
    assert (outcome.status, outcome.error_message) == ("error", "The answer's code is 200 to 599.")
    answers = []
    _respond({"code": 204, "body": "first_item"}, answers)
    assert (answers[0]["kind"], answers[0]["body"]) == ("empty", None)


def test_the_answer_is_cleared_once_given(world, make_client):  # noqa: F811
    """M12: the answer is kept only until the call has it."""
    from sqlalchemy import select

    from flowyard.models import Execution

    client, people, ids = world
    first = node("r", "respondToWebhook", "First", {"code": 201, "body": "json", "json": {"ok": 1}}, 200)
    deploy(client, people, ids, _hook_flow(first, edges=[edge("w", "r")]))
    assert make_client(workers=1).post("/webhook/orders/new", json={}).status_code == 201
    with client.app.state.database.session() as db:
        assert [run.response for run in db.scalars(select(Execution))] == [None]


def test_an_answer_by_a_respond_step_needs_one_after_the_webhook():
    """M11: without a reachable Respond to webhook every call would wait for the whole run and get 500."""
    from flowyard import definitions

    lonely = _hook_flow(node("x", "noOp", "Nothing", None, 200), node("r", "respondToWebhook", "Away", {"code": 200}, 400, 300),
                        edges=[edge("w", "x")])
    _errors, warnings = definitions.check(lonely, full=False)
    assert [(p.node_id, p.field, p.message) for p in warnings] == [("w", "respond", definitions.NO_RESPOND_STEP)]
    errors, _ = definitions.check(lonely, full=True)
    assert ("w", "respond", definitions.NO_RESPOND_STEP) in [(p.node_id, p.field, p.message) for p in errors]
    reached = _hook_flow(node("r", "respondToWebhook", "Answer", {"code": 200}, 200), edges=[edge("w", "r")])
    assert definitions.check(reached, full=True) == ([], [])


def test_a_test_call_run_to_a_step_before_the_answer_gets_that_step_s_data(world, make_client):  # noqa: F811
    """Review of plan 19: a run to a step stops before Respond to webhook; the call got 500 no_answer,
    though nothing failed. It gets what the last step gave, as After the last step does."""
    from tests._engine import fields
    from tests._world import API, sign_in

    client, people, ids = world
    flow = _hook_flow(node("s", "set", "Shape", fields(("n", "{{ json.body.n }}")), 200),
                      node("r", "respondToWebhook", "Answer", {"code": 201, "body": "empty"}, 400),
                      edges=[edge("w", "s"), edge("s", "r")])
    with_workers = make_client(workers=1)
    sign_in(with_workers, people["mia"])
    listened = with_workers.post(f"/api/v1/workflows/{ids['Invoices']}/test-webhook",
                                 json={"node_id": "w", "definition": flow, "stop_at": "s"}, headers=API)
    assert listened.status_code == 200
    answer = with_workers.post("/webhook-test/orders/new", json={"n": 6})
    assert (answer.status_code, answer.json()["n"]) == (200, 6)
