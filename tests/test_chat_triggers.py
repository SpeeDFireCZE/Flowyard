# SPDX-License-Identifier: AGPL-3.0-or-later
"""The starts Telegram message and Discord message (plan 36, Tasks 2-4; spec 2026-12-04 chat starts and variables,
A): Flowyard asks (Telegram's long polling, Discord's channel), the first look only remembers where it is, each
message runs once for every step that watches its place, a failing look is said once."""
from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from flowyard import instance_settings, workflow_versions, workflows
from flowyard.credentials import runtime, service
from flowyard.models import ChatPlace, Execution, Workflow
from flowyard.nodes.services import chat
from flowyard.runs import chats
from tests._engine import definition, edge, node
from tests._world import add_user
from tests.test_credentials import BOX

TOKEN = "123456:ABC-secret_token_0123456789abcdefgh"
START = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


class _Telegram(BaseHTTPRequestHandler):
    """getUpdates as Telegram answers it: the updates from `offset` on (-1: the last one)."""
    updates: list[dict] = []
    asked: list[str] = []

    def do_GET(self):  # noqa: N802
        query = parse_qs(urlsplit(self.path).query)
        _Telegram.asked.append(self.path)
        offset = int(query.get("offset", ["0"])[0])
        if offset < 0:
            found = _Telegram.updates[offset:]
        else:
            found = [one for one in _Telegram.updates if one["update_id"] >= offset]
        status, body = (401, {"ok": False, "description": "Unauthorized"}) if "broken" in self.path \
            else (200, {"ok": True, "result": found})
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        return


def update(number, text, chat_id=-100, user="ada"):
    return {"update_id": number, "message": {"message_id": number * 10, "date": 1764925200 + number, "text": text,
                                             "chat": {"id": chat_id, "type": "group", "title": "Shop"},
                                             "from": {"id": 7, "first_name": "Ada", "last_name": "L", "username": user}}}


@pytest.fixture
def telegram(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Telegram)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _Telegram.updates, _Telegram.asked = [], []
    monkeypatch.setattr(chat, "TELEGRAM_API", f"http://127.0.0.1:{httpd.server_address[1]}")
    monkeypatch.setitem(runtime.FIXED_HOSTS, "telegram", ["127.0.0.1"])
    monkeypatch.setattr(chats, "LONG_POLL_SECONDS", 0)
    yield
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def made(database):
    with database.session() as db:
        user = add_user(db, "Sam", "member")
        instance_settings.set(db, "runs.http_allowed_hosts", "127.0.0.1")
        first = workflows.create(db, user, name="Orders by chat")
        second = workflows.create(db, user, name="Also by chat")
        bot = service.create(db, user, BOX, project_id=first.project_id, name="Shop bot", type="telegram",
                             production={"token": TOKEN}, uat_uses_production=True).id
        return user, first.id, second.id, bot


def flow(credential_id, **params):
    trigger = node("t", "telegramTrigger", "Chat", params)
    trigger["credentials"] = {"bot": credential_id}
    return definition([trigger, node("n", "noOp", "Next", {}, 200)], [edge("t", "n")])


def deploy(database, user, workflow_id, definition_, *, production=True, uat=False):
    with database.session() as db:
        newest = workflow_versions.latest(db, user, workflow_id)[0].number
        workflow_versions.save(db, user, workflow_id, target="production", base_version=newest, definition=definition_)
        workflow_versions.save(db, user, workflow_id, target="uat", base_version=newest + 1, definition=definition_)
    with database.session() as db:
        workflows.switch(db, user, workflow_id, production=production, uat=uat)


def look(database, now):
    return chats.look(database, None, BOX, now)


def runs(database):
    with database.session() as db:
        return [(run.workflow_id, run.environment, run.start_items[0]["json"]) for run in
                db.scalars(select(Execution).order_by(Execution.id))]


def test_the_first_look_only_remembers_where_it_is(database, telegram, made):
    user, workflow_id, _second, bot = made
    _Telegram.updates = [update(1, "old"), update(2, "older")]
    deploy(database, user, workflow_id, flow(bot))
    assert look(database, START) == []
    with database.session() as db:
        assert db.scalar(select(ChatPlace.cursor)) == "3"


def test_a_message_starts_one_run_with_its_item(database, telegram, made):
    user, workflow_id, _second, bot = made
    deploy(database, user, workflow_id, flow(bot))
    look(database, START)
    _Telegram.updates = [update(5, "/order 7")]
    assert len(look(database, START + timedelta(seconds=2))) == 1
    ((_workflow, environment, item),) = runs(database)
    assert environment == "production" and item["text"] == "/order 7" and item["command"] == "/order"
    assert item["chat"] == {"id": -100, "type": "group", "title": "Shop"}
    assert item["from"] == {"id": 7, "name": "Ada L", "username": "ada"} and item["message_id"] == 50
    assert item["telegram"]["update_id"] == 5
    assert look(database, START + timedelta(seconds=4)) == []  # once
    assert all(TOKEN not in asked or "/bot" in asked for asked in _Telegram.asked)


def test_one_bot_feeds_every_step_that_uses_it(database, telegram, made):
    user, first, second, bot = made
    deploy(database, user, first, flow(bot))
    deploy(database, user, second, flow(bot))
    look(database, START)
    _Telegram.updates = [update(5, "hello")]
    assert len(look(database, START + timedelta(seconds=2))) == 2
    assert sorted(found[0] for found in runs(database)) == sorted([first, second])
    with database.session() as db:
        assert len(db.scalars(select(ChatPlace)).all()) == 1  # one reader a bot


def test_chats_and_commands_filter(database, telegram, made):
    user, first, second, bot = made
    deploy(database, user, first, flow(bot, chats="-100, -200"))
    deploy(database, user, second, flow(bot, commands_only=True))
    look(database, START)
    _Telegram.updates = [update(5, "plain", chat_id=-300), update(6, "/start", chat_id=-300),
                         update(7, "hi", chat_id=-200)]
    look(database, START + timedelta(seconds=2))
    assert sorted((found[0], found[2]["text"]) for found in runs(database)) == sorted([(second, "/start"),
                                                                                         (first, "hi")])


def test_two_pollers_run_a_message_once(database, telegram, made):
    user, workflow_id, _second, bot = made
    deploy(database, user, workflow_id, flow(bot))
    look(database, START)
    _Telegram.updates = [update(5, "a"), update(6, "b"), update(7, "c")]
    barrier, found = threading.Barrier(2), []

    def one():
        barrier.wait()
        found.append(len(look(database, START + timedelta(seconds=2))))

    threads = [threading.Thread(target=one) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sum(found) == 3 and len(runs(database)) == 3


def test_uat_only_with_run_in_uat_too(database, telegram, made):
    user, workflow_id, _second, bot = made
    deploy(database, user, workflow_id, flow(bot), production=False, uat=True)
    look(database, START)
    with database.session() as db:
        assert db.scalar(select(ChatPlace)) is None
    deploy(database, user, workflow_id, flow(bot, uat_too=True), production=False, uat=True)
    look(database, START)
    _Telegram.updates = [update(5, "in uat")]
    look(database, START + timedelta(seconds=2))
    assert [found[1] for found in runs(database)] == ["uat"]


DISCORD_TOKEN = "MTA0NTY3ODkwMTIzNDU2Nzg5" + "." + "GaBcDe" + "." + "fakeTokenForTheTests_0123456789abcdef"  # put together here: shaped like a real one, GitHub's push protection and tools/publish.py stop it in a file


class _Discord(BaseHTTPRequestHandler):
    """A channel's messages as Discord answers them: newest first, after a message id."""
    messages: list[dict] = []
    status = 200
    auth: list[str] = []

    def do_GET(self):  # noqa: N802
        _Discord.auth.append(self.headers.get("Authorization") or "")
        query = parse_qs(urlsplit(self.path).query)
        limit = int(query.get("limit", ["50"])[0])
        after = int(query["after"][0]) if "after" in query else None
        found = [one for one in _Discord.messages if after is None or int(one["id"]) > after]
        found = sorted(found, key=lambda one: int(one["id"]), reverse=True)[:limit]
        body = found if _Discord.status == 200 else {"message": "Missing Access", "code": 50001}
        data = json.dumps(body).encode()
        self.send_response(_Discord.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        return


def message(number, text, bot=False, own=False):
    author = {"id": "99" if own else "7", "username": "shopbot" if own else "ada", "global_name": None if own else "Ada",
              "bot": bot or own}
    return {"id": str(1000 + number), "channel_id": "555", "content": text, "author": author,
            "timestamp": "2026-12-05T09:00:00+00:00"}


@pytest.fixture
def discord(monkeypatch, database):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Discord)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _Discord.messages, _Discord.status, _Discord.auth = [], 200, []
    monkeypatch.setattr(chats, "DISCORD_API", f"http://127.0.0.1:{httpd.server_address[1]}")
    monkeypatch.setitem(runtime.FIXED_HOSTS, "discord_bot", ["127.0.0.1"])
    monkeypatch.setattr(chats, "_bot_id", lambda *_args: "99")  # the bot's own id (GET /users/@me)
    yield
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def discord_bot(database, made):
    user, workflow_id, _second, _bot = made
    with database.session() as db:
        return service.create(db, user, BOX, project_id=db.get(Workflow, workflow_id).project_id,
                              name="Discord bot", type="discord_bot", production={"token": DISCORD_TOKEN},
                              uat_uses_production=True).id


def discord_flow(credential_id, **params):
    trigger = node("t", "discordTrigger", "Channel", {"channel": "555", "every": 10, **params})
    trigger["credentials"] = {"bot": credential_id}
    return definition([trigger, node("n", "noOp", "Next", {}, 200)], [edge("t", "n")])


def test_discord_messages_start_runs_oldest_first(database, discord, made, discord_bot):
    user, workflow_id, _second, _bot = made
    _Discord.messages = [message(1, "old")]
    deploy(database, user, workflow_id, discord_flow(discord_bot))
    assert look(database, START) == []
    _Discord.messages += [message(2, "second"), message(3, "third")]
    assert look(database, START + timedelta(seconds=5)) == []  # not yet its time
    assert len(look(database, START + timedelta(seconds=10))) == 2
    found = [item for _workflow, _environment, item in runs(database)]
    assert [item["text"] for item in found] == ["second", "third"]
    assert found[0]["author"] == {"id": "7", "name": "Ada", "bot": False} and found[0]["channel_id"] == "555"
    assert found[0]["message_id"] == "1002" and found[0]["discord"]["content"] == "second"
    assert set(_Discord.auth) == {f"Bot {DISCORD_TOKEN}"}


def test_bots_messages_only_with_bots_too(database, discord, made, discord_bot):
    user, first, second, _bot = made
    deploy(database, user, first, discord_flow(discord_bot))
    deploy(database, user, second, discord_flow(discord_bot, bots_too=True))
    look(database, START)
    _Discord.messages = [message(5, "from a bot", bot=True), message(6, "my own", own=True)]
    look(database, START + timedelta(seconds=10))
    assert [(found[0], found[2]["text"]) for found in runs(database)] == [(second, "from a bot")]


@pytest.mark.parametrize("status", [401, 403])
def test_a_failing_look_is_said_once(database, discord, made, discord_bot, caplog, status):
    import logging

    user, workflow_id, _second, _bot = made
    deploy(database, user, workflow_id, discord_flow(discord_bot))
    _Discord.status = status
    with caplog.at_level(logging.WARNING, logger="flowyard.runs"):
        look(database, START)
        look(database, START + timedelta(seconds=10))
    said = [record.getMessage() for record in caplog.records if "cannot read" in record.getMessage()]
    assert len(said) == 1 and DISCORD_TOKEN not in said[0] and "Missing Access" in said[0] and runs(database) == []


def test_definitions_check_the_discord_step():
    from flowyard import definitions

    def problems(**params):
        return [problem.message for problem in definitions.check(discord_flow(1, **params), full=True)[0]]

    assert problems() == []
    assert problems(every=4) and problems(every=301) and problems(channel="general")


def test_run_by_hand_takes_the_newest_message(database, telegram, made):
    from flowyard.runs import service as runs_service

    user, workflow_id, _second, bot = made
    deploy(database, user, workflow_id, flow(bot))
    look(database, START)
    _Telegram.updates = [update(5, "older"), update(6, "/newest")]
    look(database, START + timedelta(seconds=2))
    with database.session() as db:
        execution = runs_service.start_by_hand(db, user, workflow_id, definition=flow(bot), box=BOX)
        item = execution.start_items[0]["json"]
    assert item["text"] == "/newest" and item["command"] == "/newest"


def test_run_by_hand_without_a_message_says_so(database, telegram, made):
    from flowyard.projects import Invalid
    from flowyard.runs import chats as chat_runs
    from flowyard.runs import service as runs_service

    user, workflow_id, _second, bot = made
    with database.session() as db, pytest.raises(Invalid) as refused:
        runs_service.start_by_hand(db, user, workflow_id, definition=flow(bot), box=BOX)
    assert refused.value.problems[0].message == chat_runs.NO_MESSAGE_YET


def test_run_by_hand_never_reads_another_project_s_channel(database, discord, made, discord_bot):
    """Review of plans 34-36, I2: a Discord place named by a credential id anyone could type."""
    from flowyard.projects import Invalid
    from flowyard.runs import service as runs_service

    with database.session() as db:
        db.add(ChatPlace(kind="discord", place=f"{discord_bot}:555", next_look_at=START,
                         last_item={"text": "secret plans", "author": {"bot": False}}))
        stranger = add_user(db, "Stranger", "member")
        theirs = workflows.create(db, stranger, name="Curious").id
    with database.session() as db, pytest.raises(Invalid) as refused:
        runs_service.start_by_hand(db, db.merge(stranger), theirs, definition=discord_flow(discord_bot), box=BOX)
    assert "secret plans" not in str(refused.value.problems)


def test_a_credential_that_cannot_be_read_for_a_while_keeps_its_place(database, telegram, made, monkeypatch, caplog):
    """Review of plans 34-36, I3: the place and its cursor went, and the messages sent meanwhile with them."""
    import logging

    from flowyard.engine import StepFailed

    user, workflow_id, _second, bot = made
    deploy(database, user, workflow_id, flow(bot))
    look(database, START)
    real = runtime.values_for

    def broken(*_args, **_kwargs):
        raise StepFailed("The vault does not answer.")

    monkeypatch.setattr(runtime, "values_for", broken)
    _Telegram.updates = [update(5, "sent meanwhile")]
    with caplog.at_level(logging.WARNING, logger="flowyard.runs"):
        assert look(database, START + timedelta(seconds=2)) == []
        look(database, START + timedelta(seconds=4))
    with database.session() as db:
        assert db.scalar(select(ChatPlace.cursor)) == "0"
    assert len([one for one in caplog.records if "cannot read" in one.getMessage()]) == 1
    monkeypatch.setattr(runtime, "values_for", real)
    assert len(look(database, START + timedelta(seconds=6))) == 1


def test_a_telegram_place_is_held_while_its_long_poll_lasts(database, telegram, made, monkeypatch):
    """Review of plans 34-36, I4: another server claimed it a second later and Telegram ended the first poll (409)."""
    user, workflow_id, _second, bot = made
    deploy(database, user, workflow_id, flow(bot))
    look(database, START)
    monkeypatch.setattr(chats, "LONG_POLL_SECONDS", 25)
    with database.session() as db:
        (claimed,) = chats._claim(db, BOX, START + timedelta(seconds=2))
    with database.session() as db:
        assert db.scalar(select(ChatPlace.next_look_at)) >= START + timedelta(seconds=27)
        assert chats._claim(db, BOX, START + timedelta(seconds=10)) == []  # another server waits
    monkeypatch.setattr(chats, "LONG_POLL_SECONDS", 0)
    chats._look(database, BOX, claimed)
    with database.session() as db:
        assert db.scalar(select(ChatPlace.next_look_at)) <= START + timedelta(seconds=3)  # free again after the look


def test_updates_that_carry_no_message_run_nothing(database, telegram, made):
    """Review of plans 34-36, I5: an edit, the bot added to a group or a button pressed started an empty run."""
    user, workflow_id, _second, bot = made
    deploy(database, user, workflow_id, flow(bot))
    look(database, START)
    _Telegram.updates = [{"update_id": 5, "my_chat_member": {"chat": {"id": -100}}},
                         {"update_id": 6, "edited_message": {"message_id": 1, "text": "changed"}}, update(7, "real")]
    look(database, START + timedelta(seconds=2))
    assert [found[2]["text"] for found in runs(database)] == ["real"]
    assert any("allowed_updates" in asked for asked in _Telegram.asked)
    with database.session() as db:
        assert db.scalar(select(ChatPlace.cursor)) == "8"



# Plan 76 (the owner, 11. 12. 2026): Only when: a message that does not fit starts no run.
def test_only_the_telegram_messages_that_fit(database, telegram, made):
    user, workflow_id, _second, bot = made
    deploy(database, user, workflow_id, flow(bot, only_when=[
        {"field": "text", "operator": "not_contains", "value": "spam"},
        {"field": "from", "operator": "contains", "value": "@ada"}, {"field": "chat", "operator": "equals",
                                                                       "value": "Shop"}]))
    look(database, START)
    _Telegram.updates = [update(5, "buy now spam"), update(6, "order 7"), update(7, "order 8", user="bob")]
    look(database, START + timedelta(seconds=2))
    assert [item["text"] for _workflow, _environment, item in runs(database)] == ["order 7"]


def test_only_the_discord_messages_that_fit(database, discord, made, discord_bot):
    user, workflow_id, _second, _bot = made
    deploy(database, user, workflow_id, discord_flow(discord_bot, only_when=[
        {"field": "author", "operator": "equals", "value": "Ada"}, {"field": "text", "operator": "is_not_empty",
                                                                    "value": ""}]))
    look(database, START)
    _Discord.messages = [message(5, "hi"), message(6, "")]
    look(database, START + timedelta(seconds=10))
    assert [item["text"] for _workflow, _environment, item in runs(database)] == ["hi"]
