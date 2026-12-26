# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 49, Task 5: the step Form (the owner, 5. 12.: as Approval, a notification and the flow waits): the link of a
request of the kind form is sent, the run waits; filled, every item goes on with `form` and `filled_by`; expired, the
run fails in words; debugging pretends with its values."""
from __future__ import annotations

import json

from flowyard import definitions, form_fields
from flowyard.credentials.runtime import Values
from flowyard.engine import pause, walk
from flowyard.nodes.services import form_wait
from tests._engine import context, definition, edge, fields, node
from tests.test_notify_step import SEEN, server  # noqa: F401 - the fake services

LINK = "https://flow.example/fill/tok"
FIELDS = [{"kind": "text", "label": "City", "name": "city", "required": True, "hint": "", "options": []}]
PARAMS = {"channels": "ntfy", "title": "Your address, {{ json.name }}", "text": "Fill it in", "form_title": "Address",
          "fields": FIELDS}


def _flow(params):
    return definition([node("m", "manualTrigger", "Start"),
                       dict(node("f", "formWait", "Ask", {**PARAMS, **params}, 200), credentials={"ntfy": 1}),
                       node("s", "set", "After", fields(("seen", "1")), 400)],
                      [edge("m", "f"), edge("f", "s")])


def _run(server, params=None, *, resume=None, asked=None, **overrides):  # noqa: F811
    SEEN.clear()
    asked = [] if asked is None else asked
    values = {1: Values({"server": server, "topic": "x"}, ["127.0.0.1"], "ntfy", "Phone", "uat")}
    overrides.setdefault("request_approval", lambda request: asked.append(request) or LINK)
    records = []
    outcome = walk.run(_flow(params or {}), start_node_id="m",
                       first_items=[{"json": {"name": "Ada"}}, {"json": {"name": "Bob"}}],
                       context=context(allowed_hosts=["127.0.0.1"], credential=lambda chosen: values[chosen],
                                       **overrides), on_step=records.append, resume=resume)
    return outcome, records


def test_it_sends_the_link_and_waits(server):  # noqa: F811
    asked = []
    outcome, _records = _run(server, asked=asked)
    assert outcome.status == "waiting" and outcome.paused["node_id"] == "f"
    (request,) = asked
    assert request["kind"] == "form" and request["form"] == {"title": "Address", "description": "",
                                                            "fields": FIELDS, "send_label": ""}
    (sent,) = [json.loads(one["body"]) for one in SEEN]
    assert sent["title"] == "Your address, Ada" and sent["message"].endswith(LINK)


def _woken(server, wake):  # noqa: F811
    paused = _run(server)[0].paused
    return _run(server, resume={"paused": paused, "wake": wake})


def test_filled_values_reach_every_item(server):  # noqa: F811
    outcome, records = _woken(server, {"reason": "answered", "answer": "filled", "by": "Ann", "at": "2026-12-05T10:00:00",
                                       "comment": None, "values": {"city": "Brno"}})
    assert outcome.status == "success"
    asked = next(record for record in records if record.node_id == "f")
    assert [item["json"] for item in asked.outputs["main"]] == [
        {"name": "Ada", "form": {"city": "Brno"}, "filled_by": "Ann"},
        {"name": "Bob", "form": {"city": "Brno"}, "filled_by": "Ann"}]


def test_expired_fails_in_words(server):  # noqa: F811
    outcome, _records = _woken(server, {"reason": "expired", "answer": None, "by": None, "at": None, "comment": None,
                                        "values": None})
    assert outcome.status == "error" and outcome.error_message == form_wait.NOBODY_FILLED


def test_debugging_pretends_with_its_values(server):  # noqa: F811
    outcome, records = _run(server, {"debug_values": '{"city": "Test"}'}, debug=True)
    assert outcome.status == "success" and SEEN == []
    asked = next(record for record in records if record.node_id == "f")
    assert asked.outputs["main"][0]["json"]["form"] == {"city": "Test"}


def test_a_form_without_fields_is_unfinished():
    problems = [problem.message for problem in definitions.check(_flow({"fields": []}), full=True)[0]]
    assert form_fields.FORM_NEEDS_A_FIELD in problems
    assert not definitions.check(_flow({}), full=True)[0]


def test_it_waits_so_never_in_a_loop_s_batch():
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": 1}, 200),
                       dict(node("f", "formWait", "Ask", PARAMS, 400), credentials={"ntfy": 1})],
                      [edge("m", "l"), edge("l", "f", "batch"), {"from": "f", "output": "main", "to": "l",
                                                                 "input": "back"}])
    assert pause.IN_A_LOOP in [problem.message for problem in definitions.check(flow, full=True)[0]]
    assert "formWait" in pause.WAITS


def test_files_sent_become_the_items_files(server):  # noqa: F811
    ref = {"id": "f1", "name": "me.png", "mime": "image/png", "size": 9}
    _outcome, records = _woken(server, {"reason": "answered", "answer": "filled", "by": "link", "at": None,
                                        "comment": None, "values": {"city": "Brno", "_files": {"photo": ref}}})
    asked = next(record for record in records if record.node_id == "f")
    first = asked.outputs["main"][0]
    assert first["json"]["form"] == {"city": "Brno"} and first["binary"] == {"photo": ref}
