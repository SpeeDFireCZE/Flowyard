# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step Approval (plan 35, Task 3; spec 2026-12-04-flowyard-approval-design.md, 1): a request through Notify's
channels with the link, the run paused; the answer, the end of validity or a reminder after."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from flowyard import definitions
from flowyard.credentials.runtime import Values
from flowyard.engine import StepFailed, pause, walk
from flowyard.nodes.base import EXPRESSION_EXPLAINED
from flowyard.nodes.services import MESSAGES, approval, notify
from flowyard.runs import approvals
from tests._engine import context, definition, edge, fields, node
from tests.test_notify_step import SEEN, server  # noqa: F401 - the fake services

LINK = "https://flow.example/approval/tok"
NTFY = {"channels": "ntfy", "title": "Pay {{ json.name }}?", "text": "Invoice of {{ json.name }}"}


def _flow(params):
    return definition([node("m", "manualTrigger", "Start"),
                       dict(node("a", "approval", "Approve", params, 200), credentials={"ntfy": 1}),
                       node("ok", "set", "Paid", fields(("paid", "yes")), 400),
                       node("no", "set", "Refused", fields(("paid", "no")), 400, 200),
                       node("late", "set", "Late", fields(("paid", "late")), 400, 400)],
                      [edge("m", "a"), edge("a", "ok", "approved"), edge("a", "no", "rejected"),
                       edge("a", "late", "expired")])


def _run(server, params, *, resume=None, asked=None, **overrides):  # noqa: F811
    SEEN.clear()
    asked = [] if asked is None else asked
    values = {1: Values({"server": server, "topic": "pay"}, ["127.0.0.1"], "ntfy", "Phone", "uat")}

    def request_approval(request):
        asked.append(request)
        return LINK

    overrides.setdefault("request_approval", request_approval)

    records = []
    outcome = walk.run(_flow({**NTFY, **params}), start_node_id="m",
                       first_items=[{"json": {"name": "Ada"}}, {"json": {"name": "Bob"}}],
                       context=context(allowed_hosts=["127.0.0.1"], credential=lambda chosen: values[chosen],
                                       **overrides),
                       on_step=records.append, resume=resume)
    return outcome, records


def _sent():
    return [json.loads(seen["body"]) for seen in SEEN]


def test_the_step_sends_the_link_and_pauses(server):  # noqa: F811
    asked = []
    outcome, records = _run(server, {"validity": True, "valid_for": 2, "valid_unit": "hours", "comment": True},
                            asked=asked)
    assert outcome.status == "waiting" and outcome.paused["node_id"] == "a"
    assert asked == [{"node_id": "a", "mode": "link", "approvers": [], "comment_on": True,
                      "valid_for": timedelta(hours=2), "remind_after": None, "title": "Pay Ada?",
                      "text": "Invoice of Ada"}]
    (message,) = _sent()  # one request for all the items (the owner, 4. 12.)
    assert message["title"] == "Pay Ada?" and message["message"] == f"Invoice of Ada\n\n{LINK}"


def test_how_long_it_is_valid_and_when_to_remind_may_be_worked_out(server):  # noqa: F811
    """Of the first item, as the request's other words (plan 96)."""
    asked = []
    params = {"validity": True, "valid_for": "{{ json.name | length }}", "valid_unit": "days",
              "reminder": True, "remind_after": "{{ 4 / 2 }}", "remind_unit": "hours"}
    outcome, _records = _run(server, params, asked=asked)
    assert outcome.status == "waiting"
    assert (asked[0]["valid_for"], asked[0]["remind_after"]) == (timedelta(days=3), timedelta(hours=2))


@pytest.mark.parametrize("hours,why", [("{{ 0 }}", approval.BAD_VALIDITY), ("{{ 24 * 31 }}", approval.BAD_VALIDITY),
                                       ("{{ 1.5 }}", approval.BAD_VALIDITY), ("{{ json.name }}", EXPRESSION_EXPLAINED)])
def test_one_that_gives_no_such_time_sends_nothing(server, hours, why):  # noqa: F811
    asked = []
    outcome, records = _run(server, {"validity": True, "valid_for": hours, "valid_unit": "hours"}, asked=asked)
    assert (outcome.status, records[-1].error["message"], asked, SEEN) == ("error", why, [], [])


def test_a_time_behind_a_switch_that_is_off_is_not_worked_out(server):  # noqa: F811
    asked = []
    outcome, _records = _run(server, {"validity": False, "valid_for": "{{ json.nothing.there }}"}, asked=asked)
    assert outcome.status == "waiting" and asked[0]["valid_for"] is None


def _answered(server, wake):  # noqa: F811
    paused = _run(server, {"validity": True, "valid_for": 1, "valid_unit": "days"})[0].paused
    return _run(server, {"validity": True, "valid_for": 1, "valid_unit": "days"},
                resume={"paused": paused, "wake": wake})


def test_an_answer_sends_every_item_to_its_output_with_who_and_when(server):  # noqa: F811
    outcome, records = _answered(server, {"reason": "answered", "answer": "approved", "by": "Ann (ann@example.com)",
                                          "at": "2026-12-04T10:00:00+00:00", "comment": "ok"})
    assert outcome.status == "success"
    approve = next(record for record in records if record.node_id == "a")
    assert [item["json"]["approval"] for item in approve.outputs["approved"]] == [
        {"answer": "approved", "by": "Ann (ann@example.com)", "at": "2026-12-04T10:00:00+00:00", "comment": "ok"}] * 2
    assert next(record for record in records if record.node_id == "no").status == "skipped"
    assert _sent() == []  # nothing is sent at an answer


def test_expired_goes_out_through_expired(server):  # noqa: F811
    _outcome, records = _answered(server, {"reason": "expired", "answer": None, "by": None, "at": None, "comment": None})
    approve = next(record for record in records if record.node_id == "a")
    assert len(approve.outputs["expired"]) == 2 and approve.outputs["expired"][0]["json"]["approval"]["answer"] == "expired"


def test_a_reminder_is_sent_once_and_the_run_waits_again(server):  # noqa: F811
    paused = _run(server, {})[0].paused
    outcome, _records = _run(server, {}, resume={"paused": paused, "wake": {"reason": "remind"}})
    assert outcome.status == "waiting"
    (message,) = _sent()
    assert message["title"] == "Reminder: Pay Ada?" and LINK in message["message"]


def test_a_reminder_no_channel_takes_does_not_end_the_run_and_is_said(server):  # noqa: F811
    """Nobody learned of it: the snapshot kept a word nothing read. It stands in the step's console now, once the request is
    answered or expires and the step has its record."""
    paused = _run(server, {})[0].paused
    outcome, _records = _run(server.replace("127.0.0.1", "127.0.0.2"), {},
                             resume={"paused": paused, "wake": {"reason": "remind"}})
    assert outcome.status == "waiting"
    paused = json.loads(json.dumps(outcome.paused))  # as the database keeps it
    outcome, records = _run(server, {}, resume={"paused": paused, "wake": {"reason": "answered", "answer": "approved"}})
    assert outcome.status == "success" and _sent() == []
    (line,) = next(record for record in records if record.node_id == "a").log
    assert line["message"] == approval.NOT_REMINDED and line["values"]["channel"] == "ntfy"
    assert line["values"]["why_said"] == MESSAGES["blocked"]


def test_a_request_one_channel_did_not_take_is_said_too(server, monkeypatch):  # noqa: F811
    def refused(_ctx, _title, _text):
        raise StepFailed("No, {who}.", who="Ada")

    monkeypatch.setitem(notify.SENDERS, "discord", refused)
    outcome, _records = _run(server, {"channels": "ntfy, discord"})
    assert outcome.status == "waiting" and len(_sent()) == 1
    _outcome, records = _run(server, {"channels": "ntfy, discord"}, resume={
        "paused": json.loads(json.dumps(outcome.paused)), "wake": {"reason": "expired"}})
    (line,) = next(record for record in records if record.node_id == "a").log
    assert line == {"message": notify.DID_NOT_TAKE, "values": {"who": "Ada", "channel": "Discord", "why_said": "No, {who}."}}


def test_without_a_public_address_the_step_says_so(server):  # noqa: F811
    def refuse(_request):
        raise StepFailed(approvals.NO_PUBLIC_URL)

    outcome, _records = _run(server, {}, request_approval=refuse)
    assert outcome.status == "error" and outcome.error_message == approvals.NO_PUBLIC_URL and _sent() == []


def test_a_waited_call_refuses_approval(server):  # noqa: F811
    from flowyard.nodes.services import approval

    outcome, _records = _run(server, {}, called_waiting=True)
    assert outcome.status == "error" and outcome.error_message == approval.CALLED_WAITING and _sent() == []


def test_debugging_pretends_the_answer_and_sends_nothing(server):  # noqa: F811
    outcome, records = _run(server, {"debug_answer": "rejected"}, debug=True)
    assert outcome.status == "success" and _sent() == []
    approve = next(record for record in records if record.node_id == "a")
    assert approve.outputs["rejected"][0]["json"]["approval"]["answer"] == "rejected"


def _problems(params):
    flow = _flow({**NTFY, **params})
    return [problem.message for problem in definitions.check(flow, full=True)[0]]


@pytest.mark.parametrize("params", [{"validity": True, "valid_for": 0, "valid_unit": "hours"},
                                    {"validity": True, "valid_for": 31, "valid_unit": "days"},
                                    {"validity": True, "valid_for": 10**12, "valid_unit": "days"},  # 500 at each check
                                    {"validity": True, "valid_for": 1.5, "valid_unit": "days"},
                                    {"reminder": True, "remind_after": 10**12, "remind_unit": "days"},
                                    {"validity": True, "valid_for": 2, "valid_unit": "hours", "reminder": True,
                                     "remind_after": 2, "remind_unit": "hours"},
                                    {"who": "signed_in", "approvers": []}])
def test_definitions_refuse_bad_ranges_and_a_signed_in_request_without_people(params):
    assert _problems(params)


def test_definitions_refuse_approval_in_a_loop():
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": 1}, 200),
                       dict(node("a", "approval", "Approve", NTFY, 400), credentials={"ntfy": 1})],
                      [edge("m", "l"), edge("l", "a", "batch"), {"from": "a", "output": "approved", "to": "l",
                                                                 "input": "back"}])
    assert pause.IN_A_LOOP in [problem.message for problem in definitions.check(flow, full=True)[0]]


def test_a_good_approval_passes_the_definitions():
    assert _problems({"validity": True, "valid_for": 30, "valid_unit": "days", "reminder": True, "remind_after": 29,
                      "remind_unit": "days", "who": "signed_in", "approvers": ["user-1", "group-2"]}) == []


@pytest.mark.parametrize("step", ["approval", "notify"])
def test_each_channel_s_credential_shows_only_while_its_channel_is_ticked(step):
    """The owner, 4. 12.: with only e-mail ticked, Approval showed the credentials of every channel."""
    from flowyard import nodes

    described = next(one for one in nodes.describe() if one["type"] == step)
    assert {slot["name"]: slot.get("shown_when") for slot in described["credentials"]} == {
        "smtp": {"channels": ["email"]}, "telegram": {"channels": ["telegram"]},
        "discord": {"channels": ["discord"]}, "ntfy": {"channels": ["ntfy"]}}
