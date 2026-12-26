# SPDX-License-Identifier: AGPL-3.0-or-later
"""The looks of the mailboxes and the chats, by the pollers the server runs (audit of 24. 12. 2026): what came is caught
up with, nothing one look does takes a mail from another, one odd mail, a quiet bot or a restart holds nobody up."""
from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from flowyard import maintenance, workflows
from flowyard.credentials import service
from flowyard.engine import StepFailed
from flowyard.models import ChatPlace, MailState, NotificationState, Workflow, utcnow
from flowyard.nodes.services import imapconnect
from flowyard.projects import Invalid
from flowyard.runs import chats, mailboxes, pollers
from flowyard.runs import service as runs_service
from flowyard.web import create_app
from tests import test_chat_triggers as talks
from tests.fakes import imap
from tests.test_chat_triggers import _Discord, _Telegram, discord, telegram  # noqa: F401 - fixtures
from tests.test_mailboxes import BOX, START, deploy, flow, look, made, mail, runs, server  # noqa: F401 - fixtures

talked = talks.made  # the chats' own `made`


@pytest.fixture
def made_bot(database, talked):
    """A Discord bot of the chats' own user (discord_bot asks for `made`, the mailboxes' here)."""
    user, first, _second, _bot = talked
    with database.session() as db:
        return service.create(db, user, talks.BOX, project_id=db.get(Workflow, first).project_id, name="Discord bot",
                              type="discord_bot", production={"token": talks.DISCORD_TOKEN}, uat_uses_production=True).id


@pytest.fixture(autouse=True)
def _over():
    yield
    maintenance.end()


def _subjects(database, environment="production"):
    return [item["json"]["subject"] for found, _trigger, item in runs(database) if found == environment]


# --- mailboxes -------------------------------------------------------------------------------------------------------

def test_more_mail_than_a_look_takes_is_caught_up_with(database, server, made):  # noqa: F811
    """A mailbox looked at once a day took 20 of 30 mails a day, for good."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id, every=1440))
    look(database, files, START)
    for number in range(45):
        box.folders["INBOX"].add(mail(f"Order {number}"))
    day = START + timedelta(days=1)
    assert [len(look(database, files, day + timedelta(seconds=20 * number))) for number in range(4)] == [20, 20, 5, 0]
    with database.session() as db:  # and then a day later again
        assert db.scalar(select(MailState.next_look_at)) == day + timedelta(seconds=40, days=1)


def _sizes_said(monkeypatch, said):
    """The server says these sizes of the mails (Exchange gives an estimate)."""
    original = imap._Handler.say

    def say(self, line):
        for uid, size in said.items():
            if isinstance(line, str) and "RFC822.SIZE" in line and f"UID {uid} " in line:
                line = line[:line.index("RFC822.SIZE")] + f"RFC822.SIZE {size})"
        original(self, line)

    monkeypatch.setattr(imap._Handler, "say", say)


def test_a_mail_larger_than_its_server_says_is_passed_over(database, server, made, monkeypatch, caplog):  # noqa: F811
    """The look failed at it, every next one too: nothing after it ever ran."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    monkeypatch.setattr(mailboxes, "MAX_MAIL", 3000)
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    box.folders["INBOX"].add(mail("the large one", attachment=b"x" * 1950))
    _sizes_said(monkeypatch, {1: 2990})
    for number in range(3):
        box.folders["INBOX"].add(mail(f"Order {number}"))
    at = START + timedelta(minutes=5)
    with caplog.at_level(logging.WARNING, logger="flowyard.runs"):
        look(database, files, at)
        look(database, files, at)  # its connection was spent: the rest at the next pass
    assert _subjects(database) == ["Order 0", "Order 1", "Order 2"]
    assert any("passed over: larger than its server said" in one.getMessage() for one in caplog.records)
    with database.session() as db:
        assert db.scalar(select(MailState.last_problem)) is None


def test_a_large_mail_that_takes_all_the_time_twice_is_passed_over(database, server, made, monkeypatch):  # noqa: F811
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    slow = box.folders["INBOX"].add(mail("slow", attachment=b"x" * (mailboxes.SLOW_MAIL + 10)))
    box.folders["INBOX"].add(mail("Order 1"))
    original = mailboxes._body

    def body(client, uid):
        if uid == slow:
            raise StepFailed(imapconnect.TOO_LONG)
        return original(client, uid)

    monkeypatch.setattr(mailboxes, "_body", body)
    look(database, files, START + timedelta(minutes=5))
    assert _subjects(database) == []
    with database.session() as db:  # said, and tried once more
        assert db.scalar(select(MailState.last_problem)) == imapconnect.TOO_LONG
    look(database, files, START + timedelta(minutes=10))
    look(database, files, START + timedelta(minutes=10))
    assert _subjects(database) == ["Order 1"]


def test_moving_mails_takes_none_from_another_look_at_the_folder(database, server, made):  # noqa: F811
    """With Move and Run in UAT too production ran only the mails UAT had not moved away before."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id, after="move", move_to="Done", uat_too=True), uat=True)
    look(database, files, START)
    with database.session() as db:  # UAT's looks come between production's
        db.execute(update(MailState).where(MailState.environment == "uat").values(next_look_at=START + timedelta(minutes=7)))
    sent = []
    for minute in range(1, 45):
        if minute in (3, 6, 13, 16, 23, 26):
            sent.append(f"Order at :{minute:02}")
            box.folders["INBOX"].add(mail(sent[-1]))
        look(database, files, START + timedelta(minutes=minute))
    assert _subjects(database) == sent and _subjects(database, "uat") == sent
    assert box.folders["INBOX"].mails == [] and len(box.folders["Done"].mails) == len(sent)  # and all are moved


def test_another_workflow_s_look_is_waited_for_unless_it_fails(database, server, made):  # noqa: F811
    box, _port = server
    user, first, credential_id, files = made
    with database.session() as db:
        second = workflows.create(db, user, name="Also by mail").id
        db.flush()
    deploy(database, user, first, flow(credential_id, after="move", move_to="Done"))
    deploy(database, user, second, flow(credential_id, after="leave"))
    look(database, files, START)
    with database.session() as db:
        db.execute(update(MailState).where(MailState.workflow_id == second).values(next_look_at=START + timedelta(hours=3)))
    box.folders["INBOX"].add(mail("Order 1"))
    look(database, files, START + timedelta(minutes=5))
    assert len(box.folders["INBOX"].mails) == 1  # the second has not had it yet
    state = {"last_problem": "LOGIN failed", "failing_since": START}
    with database.session() as db:  # the second's mailbox cannot be read: for a day it is waited for, then holds up nobody
        db.execute(update(MailState).where(MailState.workflow_id == second).values(**state))
    look(database, files, START + timedelta(minutes=10))
    assert len(box.folders["INBOX"].mails) == 1
    with database.session() as db:
        db.execute(update(MailState).where(MailState.workflow_id == second).values(next_look_at=START + timedelta(days=9)))
    look(database, files, START + timedelta(days=1, minutes=10))
    assert box.folders["INBOX"].mails == [] and len(box.folders["Done"].mails) == 1


def test_a_look_whose_queue_is_full_is_waited_for(database, server, made, monkeypatch):  # noqa: F811
    """Its mails wait for its next look: the other workflow's Move took them away (review of the audit's changes)."""
    from flowyard.runs import start as starts

    box, _port = server
    user, first, credential_id, files = made
    with database.session() as db:
        second = workflows.create(db, user, name="Also by mail").id
    deploy(database, user, first, flow(credential_id, after="move", move_to="Done"))
    deploy(database, user, second, flow(credential_id, after="leave"))
    look(database, files, START)
    real, full = starts.queue_run, [True]

    def queue_run(db, workflow, **more):
        if workflow.id == second and full:
            raise starts.QueueFull()
        return real(db, workflow, **more)

    monkeypatch.setattr(starts, "queue_run", queue_run)
    for number in (1, 2):
        box.folders["INBOX"].add(mail(f"Order {number}"))
        look(database, files, START + timedelta(days=number))  # also for longer than a day
    full.clear()
    for days in (3, 4):
        look(database, files, START + timedelta(days=days))
    assert sorted(_subjects(database)) == ["Order 1", "Order 1", "Order 2", "Order 2"] and box.folders["INBOX"].mails == []


@pytest.mark.parametrize("bad", [True, False])
def test_a_mail_the_server_does_not_move_stops_no_look(database, server, made, bad):  # noqa: F811
    """A MOVE answered with BAD raised, before new mail was read, in every look from then on (review of the audit's
    changes)."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id, after="move", move_to="Done", uat_too=True), uat=True)
    look(database, files, START)
    box.refuse["UID MOVE"] = "Command Argument Error. 11"
    box.bad = {"UID MOVE"} if bad else set()
    queued = []
    for number in range(1, 5):
        box.folders["INBOX"].add(mail(f"Order {number}"))
        queued.append(len(look(database, files, START + timedelta(minutes=5 * number + 1))))
    assert queued == [2, 2, 2, 2]
    with database.session() as db:
        assert set(db.scalars(select(MailState.last_problem))) == {None}


def test_a_stop_during_a_look_is_no_failure_and_the_look_is_given_back(database, server, made, caplog):  # noqa: F811
    """Every update of Flowyard that met a look told people their mailbox did not answer, and skipped the look."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id, every=1440))
    look(database, files, utcnow() - timedelta(days=2))
    box.folders["INBOX"].add(mail("new"))
    box.drip = 0.2
    poller = mailboxes.poller(database, files, BOX)
    with caplog.at_level(logging.INFO, logger="flowyard.runs"):
        (busy,) = poller.round(utcnow())
        time.sleep(0.5)
        poller.stop()
        busy.join(20)
    box.drip = 0
    assert not caplog.records and not busy.is_alive()
    with database.session() as db:
        state = db.scalar(select(MailState))
        assert state.last_problem is None and state.next_look_at <= utcnow()
        assert db.scalar(select(NotificationState.key)) is None
    assert len(look(database, files, utcnow())) == 1  # the next server's first pass


@pytest.mark.parametrize("way", ["stop", "restart"])
def test_what_ends_the_server_ends_all_of_it(settings, monkeypatch, way):
    """With the database away the first stop that asked it left out the rest: the runs' time to finish, the notices and the
    log that wait; and a restart from Settings gave no mailbox and no chat back (review of the audit's changes)."""
    from flowyard import restart

    app, ended = create_app(settings), []
    away = OperationalError("SELECT 1", None, Exception("connection refused"))
    for name, one, what in (("mail", app.state.pollers[0], away), ("chats", app.state.pollers[1], None), ("Jira", app.state.pollers[2], None),
                            ("runs", app.state.workers, None), ("log", app.state.logs, None)):
        def stop(*_given, real=one.stop, name=name, what=what, **_more):
            ended.append(name)
            real()
            if what:
                raise what

        monkeypatch.setattr(one, "stop", stop)
    monkeypatch.setattr(restart.os, "execv", lambda *_command: ended.append("begun anew"))
    if way == "stop":
        with TestClient(app):
            pass
        assert ended == ["mail", "chats", "Jira", "runs", "log"]
    else:
        restart._restart(app, 0)
        assert ended == ["mail", "chats", "Jira", "log", "begun anew"]


def test_a_mail_read_while_the_database_moves_waits_for_the_new_one(database, server, made, monkeypatch):  # noqa: F811
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id, after="move", move_to="Done"))
    look(database, files, START)
    box.folders["INBOX"].add(mail("Order 7"))
    original = mailboxes._body
    monkeypatch.setattr(mailboxes, "_body", lambda client, uid: maintenance.try_begin("move") and original(client, uid))
    assert look(database, files, START + timedelta(minutes=5)) == []
    assert len(box.folders["INBOX"].mails) == 1
    with database.session() as db:
        assert db.scalar(select(MailState.last_uid)) == 0


def test_a_run_by_hand_asks_a_large_folder_for_its_newest_mail_only(database, server, made):  # noqa: F811
    """The list of 130 000 mails on one line was more than a line may have."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    raw = mail("one of many")
    box.folders["INBOX"].mails = [[uid, set(), raw] for uid in range(1_000_000, 1_130_000)]
    with database.session() as db:
        run = runs_service.start_by_hand(db, user, workflow_id, definition=flow(credential_id), box=BOX, files=files)
        assert run.start_items[0]["json"]["subject"] == "one of many"


# --- chats -----------------------------------------------------------------------------------------------------------

def test_quiet_bots_hold_no_channel_up(database, telegram, discord, talked, made_bot, monkeypatch):  # noqa: F811
    """A bot's question waits at Telegram for up to 25 s; four of them held every place there was."""
    user, first, _second, _bot = talked
    released, original = threading.Event(), _Telegram.do_GET

    def held(self):
        if int(parse_qs(urlsplit(self.path).query).get("offset", ["0"])[0]) >= 0:
            released.wait(20)
        original(self)

    monkeypatch.setattr(_Telegram, "do_GET", held)
    with database.session() as db:
        project = db.get(Workflow, first).project_id
        bots = [(workflows.create(db, user, name=f"Bot {number}").id,
                 service.create(db, user, talks.BOX, project_id=project, name=f"Bot {number}", type="telegram",
                                production={"token": f"{talks.TOKEN}{number}"}, uat_uses_production=True).id)
                for number in range(pollers.AT_ONCE + 2)]
    for workflow_id, credential in bots:
        talks.deploy(database, user, workflow_id, talks.flow(credential))
    talks.deploy(database, user, first, talks.discord_flow(made_bot, every=5))
    poller = chats.poller(database, talks.BOX)
    try:
        for one in poller.round(talks.START):  # where each place is
            one.join(20)
        _Discord.messages.append(talks.message(1, "hello"))
        poller.round(talks.START + timedelta(seconds=6))
        waited = time.monotonic() + 8
        while not talks.runs(database) and time.monotonic() < waited:
            time.sleep(0.05)
        assert [item["text"] for _workflow, _environment, item in talks.runs(database)] == ["hello"]
    finally:
        released.set()
        poller.stop()


def test_a_busy_channel_is_caught_up_with(database, discord, talked, made_bot, monkeypatch):  # noqa: F811
    user, first, _second, _bot = talked
    monkeypatch.setattr(chats, "MAX_MESSAGES", 10)
    talks.deploy(database, user, first, talks.discord_flow(made_bot, every=300))
    talks.look(database, talks.START)
    everything = [talks.message(number, f"m{number}") for number in range(1, 26)]
    at, counts = talks.START + timedelta(seconds=300), []
    for number in range(4):  # Discord gives the oldest ones after the one asked for
        newest = max((int(item["message_id"]) for _w, _e, item in talks.runs(database)), default=1000)
        _Discord.messages = [one for one in everything if int(one["id"]) <= newest + 10]
        counts.append(len(talks.look(database, at + timedelta(seconds=number))))
    assert counts == [10, 10, 5, 0]


def test_a_bot_telegram_refuses_is_asked_twice_a_minute_not_each_second(database, telegram, talked):  # noqa: F811
    user, first, _second, _bot = talked
    with database.session() as db:
        bot = service.create(db, user, talks.BOX, project_id=db.get(Workflow, first).project_id, name="Revoked", type="telegram",
                             production={"token": "123456:broken-token-0123456789abcdef"}, uat_uses_production=True).id
    talks.deploy(database, user, first, talks.flow(bot))
    for second in range(120):
        talks.look(database, talks.START + timedelta(seconds=second))
    assert 3 <= len(_Telegram.asked) <= 5


def test_a_message_that_comes_after_the_stop_is_left_to_the_next_server(database, telegram, talked, monkeypatch):  # noqa: F811
    user, first, _second, bot = talked
    talks.deploy(database, user, first, talks.flow(bot))
    talks.look(database, talks.START)
    released, original = threading.Event(), _Telegram.do_GET
    monkeypatch.setattr(_Telegram, "do_GET", lambda self: released.wait(20) and original(self))
    poller = chats.poller(database, talks.BOX)
    (waiting,) = poller.round(talks.START + timedelta(seconds=2))
    poller.stop()
    with database.session() as db:
        assert db.scalar(select(ChatPlace.next_look_at)) <= utcnow()  # it was held for 40 s
    _Telegram.updates = [talks.update(5, "hello")]
    released.set()
    waiting.join(20)
    assert talks.runs(database) == []
    assert len(talks.look(database, utcnow())) == 1


def test_a_run_by_hand_says_why_there_is_no_message(database, telegram, talked, monkeypatch):  # noqa: F811
    user, first, _second, bot = talked

    def by_hand():
        with database.session() as db, pytest.raises(Invalid) as refused:
            runs_service.start_by_hand(db, user, first, definition=talks.flow(bot), box=talks.BOX)
        return refused.value.problems[0].message

    assert by_hand() == chats.NOBODY_ASKS  # nobody asks Telegram until the workflow is on
    talks.deploy(database, user, first, talks.flow(bot))
    talks.look(database, talks.START)
    assert by_hand() == chats.NO_MESSAGE_YET

    def down(*_args, **_kwargs):
        raise StepFailed("The vault does not answer.")

    monkeypatch.setattr("flowyard.credentials.runtime.reader", down)
    assert by_hand() == "The vault does not answer."


# --- both ------------------------------------------------------------------------------------------------------------

def test_the_starts_that_are_on_are_read_once_a_version(database, talked):
    """Every workflow that is on was read whole, with both its versions, each second."""
    from sqlalchemy import event

    from flowyard.runs import start

    user, first, second, bot = talked
    talks.deploy(database, user, first, talks.flow(bot, uat_too=True), uat=True)
    talks.deploy(database, user, second, talks.flow(bot))
    asked = []

    def told(_connection, _cursor, statement, *_rest):
        asked.append(statement)

    event.listen(database.engine, "before_cursor_execute", told)
    try:
        for _ in range(2):
            asked.clear()
            with database.session() as db:
                found = [(one.workflow_id, one.environment, one.node["id"], one.number)
                         for one in start.starts_on(db, "telegramTrigger")]
        assert sorted(found) == sorted([(first, "production", "t", 2), (first, "uat", "t", 2), (second, "production", "t", 2)])
        assert len(asked) == 2 and not any("definition" in one for one in asked)
    finally:
        event.remove(database.engine, "before_cursor_execute", told)
    with database.session() as db:
        workflows.switch(db, user, first, production=False)
        workflows.delete(db, user, second)
        assert [(one.workflow_id, one.environment) for one in start.starts_on(db, "telegramTrigger")] == [(first, "uat")]
        assert list(start.starts_on(db, "scheduleTrigger")) == []


def test_a_look_that_breaks_frees_its_place(database, caplog):
    def broken(place, stopping):
        raise ValueError("a secret in its words")

    given = []
    poller = pollers.Poller("test", database, claim=lambda db, now, busy: [] if 1 in busy else [{"id": 1}], look=broken,
                            give_back=lambda db, place, now: given.append(place["id"]), every=60)
    for _ in range(2):
        (one,) = poller.round(utcnow())
        one.join(10)
    assert caplog.text.count("a look of the test failed: ValueError") == 2 and "secret" not in caplog.text
    assert poller.busy == {}
    poller.stop()
    assert given == []
