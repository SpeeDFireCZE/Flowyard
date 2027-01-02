# SPDX-License-Identifier: AGPL-3.0-or-later
"""The logs sent on (plan 42, spec 2026-12-05 log shipping; plan 85): what each target is sent, the settings, and the
application log, whose lines wait in memory. The logs of the database are in test_log_rows.py."""
from __future__ import annotations

import base64
import contextlib
import dataclasses
import json
import logging
import re
import threading
from email import message_from_string, policy

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from flowyard import instance_settings, logship, mail
from flowyard.logship import feed as feeds, setting, targets
from flowyard.models import AuditEvent, Setting
from flowyard.net.client import Answer, RequestFailed
from flowyard.nodes.services import chat
from flowyard.notifications import channels
from flowyard.projects import Invalid
from flowyard.secret_box import SecretBox
from tests._logs import ADDRESS, Target, choose, feed, feeds_of, record, saved, told_to_people
from tests._world import build, sign_in, until
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login
from tests.fakes import smtp


@pytest.fixture
def post(client):
    """The instance's mail server, and what it was given."""
    smtp.RECEIVED.clear()
    found, port = smtp.start()
    with client.app.state.database.session() as db:
        for field, value in {"host": "127.0.0.1", "port": str(port), "security": "none", "sender": "flowyard@example.com"}.items():
            instance_settings.set(db, mail.KEY_PREFIX + field, value)
    yield smtp.RECEIVED
    found.shutdown()
    found.server_close()


@pytest.fixture
def messages(client, monkeypatch):
    return told_to_people(client, monkeypatch)


# --- to a machine -----------------------------------------------------------------------------------------------------

def test_bulk_goes_to_one_index_line_by_line(client):
    target = Target()
    made = feed(client, send=target, kind="bulk", index="flowyard-logs")
    made.handler.emit(record("first"))
    made.handler.emit(record("second ž", logging.WARNING))
    made.look()
    [call] = target.calls
    assert call["url"] == ADDRESS + "/_bulk" and call["allowed"] == ["logs.internal"]
    assert call["headers"]["Content-Type"] == "application/x-ndjson"
    lines = [json.loads(line) for line in call["body"].decode().splitlines()]
    assert lines[0] == {"index": {"_index": "flowyard-logs"}} and lines[2] == lines[0]
    assert [lines[1]["message"], lines[3]["message"]] == ["first", "second ž"]
    assert lines[3]["level"] == "WARNING" and lines[1]["service"] == "flowyard" and "@timestamp" in lines[1]
    assert made.status(None)["waiting"] == 0


@pytest.mark.parametrize(("chosen", "header"), [
    ({"auth": "basic", "user": "shipper", "secret": "pa55word"}, "Basic " + base64.b64encode(b"shipper:pa55word").decode()),
    ({"auth": "apikey", "secret": "abc123key"}, "ApiKey abc123key"), ({"auth": "bearer", "secret": "abc123key"}, "Bearer abc123key"),
    ({}, None)])
def test_a_webhook_gets_a_json_array_signed_in_as_chosen(client, chosen, header):
    target = Target()
    made = feed(client, send=target, kind="json", **chosen)
    made.handler.emit(record("one"))
    made.look()
    [call] = target.calls
    assert call["url"] == ADDRESS and json.loads(call["body"])[0]["message"] == "one"
    assert call["headers"].get("Authorization") == header


def test_secrets_are_masked_before_they_go(client):
    target = Target()
    made = feed(client, send=target)
    made.handler.emit(record(f"key {client.app.state.settings.secret_key} and password=hunter22"))
    made.look()
    sent = target.calls[0]["body"].decode()
    assert client.app.state.settings.secret_key not in sent and "hunter22" not in sent


def test_secrets_are_masked_on_a_machine_just_started_too(client, monkeypatch):
    """time.monotonic() counts from the machine's start: compared with 0 the secrets were first read five minutes after
    a reboot, and until then the lines went out as they were."""
    monkeypatch.setattr(feeds.time, "monotonic", lambda: 40.0)
    test_secrets_are_masked_before_they_go(client)


def test_a_bulk_that_may_go_twice_is_one_document_each(client):
    chosen = logship.Shipping(url=ADDRESS)
    lines = [[json.loads(line) for line in targets.body(chosen, [{"message": said}], once=True)[1].splitlines()] for said in ("a", "a", "b")]
    first, again, other = (one[0]["index"]["_id"] for one in lines)
    assert first == again != other


# --- the application log ----------------------------------------------------------------------------------------------

def test_the_own_lines_and_lower_levels_stay_out(client):
    made = feed(client, level="WARNING")
    made.start()
    try:
        for name, level, said in (("flowyard.runs", logging.INFO, "info"), ("flowyard.logship", logging.ERROR, "about itself"),
                                  ("httpx", logging.ERROR, "httpx says"), ("flowyard.runs", logging.ERROR, "kept")):
            logging.getLogger(name).log(level, said)
        assert made.status(None)["waiting"] == 1
    finally:
        made.end(feeds.CHANGED)
    logging.getLogger("flowyard.runs").error("after it ended")
    made.look()
    assert [one["message"] for one in made.send.sent()] == ["kept"]


def test_what_does_not_go_waits_and_goes_later_in_order(client, monkeypatch, caplog):
    """A target away for a minute lost what was logged meanwhile: three tries, and the batch was left out."""
    monkeypatch.setattr(feeds, "BATCH", 4)
    target = Target([RequestFailed("failed", detail="ConnectError: refused")] * 5)
    made = feed(client, send=target)
    for number in range(6):
        made.handler.emit(record(f"line {number}"))
    pauses = []
    for _ in range(5):
        made.look()
        pauses.append(made.pause)
    assert [len(target.documents(at)) for at in range(5)] == [4, 2, 1, 1, 1] and pauses == [0.0, 0.0, 2.0, 4.0, 8.0]
    status = made.status(None)
    assert status["waiting"] == 6 and status["left_out"] == 0 and status["sent_at"] is None
    assert status["error"][0] == channels.NOT_REACHED and status["error"][1]["service"] == "logs.internal"
    made.look()
    assert [one["message"] for one in target.sent(since=5)] == [f"line {number}" for number in range(6)]
    assert made.pause == 0 and made.status(None)["error"] is None
    said = [one.getMessage() for one in caplog.records if one.name == "flowyard.logship"]
    assert len(said) == 2 and "it waits" in said[0] and "again" in said[1]  # not at each try


def test_a_line_that_finds_no_room_is_left_out_and_counted(client, monkeypatch):
    monkeypatch.setattr(feeds, "MAX_QUEUE", 2)
    made = feed(client)
    for number in range(3):
        made.handler.emit(record(f"line {number}"))
    assert made.status(None)["left_out"] == 1 and made.status(None)["waiting"] == 2


def test_a_target_that_takes_less_at_once_gets_it_all(client, monkeypatch):
    """HTTP 413 of a proxy in front of it, or a slow one that runs out of time."""
    monkeypatch.setattr(feeds, "BATCH", 8)

    class Small(Target):
        def __call__(self, method, url, **given):
            super().__call__(method, url, **given)
            return Answer(413 if len(self.documents()) > 2 else 200, {}, "")

    target = Small()
    made = feed(client, send=target, kind="json")
    for number in range(8):
        made.handler.emit(record(f"line {number}"))
    for _ in range(20):
        made.look()
    went = [one["message"] for at in range(len(target.calls)) if len(target.documents(at)) <= 2 for one in target.documents(at)]
    assert went == [f"line {number}" for number in range(8)] and made.left_out == 0


def test_one_line_the_target_never_takes_holds_no_other(client):
    class Strict(Target):
        def __call__(self, method, url, **given):
            super().__call__(method, url, **given)
            return Answer(400 if "bad" in str(self.documents()) else 200, {}, "")

    target = Strict()
    made = feed(client, send=target, kind="json")
    for said in ("one", "bad", "two"):
        made.handler.emit(record(said))
    for _ in range(6):
        made.look()
    went = [one["message"] for at in range(len(target.calls)) for one in target.documents(at) if "bad" not in str(target.documents(at))]
    assert went == ["one", "two"] and made.status(None)["waiting"] == 0 and made.left_out == 1


def test_of_a_bulk_taken_in_part_only_what_may_pass_goes_again(client):
    """The whole batch went again: what was taken the first time came in up to three times."""
    codes = [{"index": {"status": 201}}, {"index": {"status": 429, "error": {"type": "es_rejected_execution_exception"}}},
             {"index": {"status": 400, "error": {"type": "mapper_parsing_exception"}}}]
    target = Target([Answer(200, {}, json.dumps({"took": 1, "errors": True, "items": codes}))])
    made = feed(client, send=target)
    for word in ("taken", "busy", "refused"):
        made.handler.emit(record(word))
    made.look()
    assert made.status(None)["error"] == (targets.TOOK_A_PART, {"service": "logs.internal", "status": "HTTP 400"})
    made.look()
    assert [[one["message"] for one in target.documents(at)] for at in range(2)] == [["taken", "busy", "refused"], ["busy"]]
    assert made.status(None)["waiting"] == 0 and made.left_out == 1


def test_errors_without_a_line_count_as_a_busy_target(client):
    outcome = targets.post(logship.Shipping(url=ADDRESS), None, [{"message": "x"}],
                           send=Target([Answer(200, {}, '{"took":1,"errors":true,"items":[]}')]))
    assert list(outcome.again) == [0] and outcome.went == 0


def test_one_odd_line_ends_no_sending(client, monkeypatch):
    """Half of an emoji, or a file's name that is no UTF-8, cannot be written: its batch was lost, and the thread ended
    without a word."""
    target = Target()
    made = feed(client, send=target)
    made.handler.emit(record("cut \ud83d"))
    made.look()
    assert target.documents()[0]["message"] == "cut �"
    monkeypatch.setattr(made, "take", lambda _last: (_ for _ in ()).throw(RuntimeError("anything else")))
    made.look()
    assert made.pause == 2.0  # and the next look comes


def test_the_server_s_stop_sends_what_waits_and_turning_it_off_does_not(client):
    target = Target()
    choose(client, "app")
    logs = feeds_of(client, target)
    logs.start()
    logging.getLogger("flowyard.runs").warning("last words")
    logs.stop()
    assert "last words" in [one["message"] for one in target.sent()] and logs.of == {}
    logs = feeds_of(client, target)
    logs.start()
    try:
        going = logs.of["app"]
        logging.getLogger("flowyard.runs").warning("not any more")
        saved(client, logs, "app", on="")
        going.join()
        assert logs.of == {} and "not any more" not in str(target.sent())
    finally:
        logs.stop()


def test_another_choice_is_another_feed_and_the_same_one_goes_on(client):
    logs = feeds_of(client)
    choose(client, "app")
    logs.start()
    try:
        first = logs.of["app"]
        saved(client, logs, "app")
        logs.look()
        assert logs.of["app"] is first
        saved(client, logs, "app", level="ERROR")
        assert logs.of["app"] is not first and first.handler not in logging.getLogger().handlers
        assert logs.of["app"].handler in logging.getLogger().handlers
    finally:
        logs.stop()


def test_two_saves_at_one_moment_make_one_feed(client, monkeypatch):
    """A double click on Save: the first feed was lost and went on, so each line of the log went twice until a restart."""
    logs = feeds_of(client)
    choose(client, "app")
    at_once, really = threading.Barrier(2, timeout=0.5), logship.Feeds._made

    def made(self, *given):
        with contextlib.suppress(threading.BrokenBarrierError):  # the other waits its turn
            at_once.wait()
        return really(self, *given)

    monkeypatch.setattr(logship.Feeds, "_made", made)
    both = [threading.Thread(target=logs.look) for _ in range(2)]
    for one in both:
        one.start()
    for one in both:
        one.join()
    listening = [one for one in logging.getLogger().handlers if isinstance(one, feeds.Handler)]
    try:
        assert len(listening) == 1
    finally:
        logs.stop()
        for one in listening:
            one.feed.end(feeds.CHANGED)


def test_what_waited_goes_to_the_mended_target(client, monkeypatch):
    """A token ran out, 300 lines waited, the admin typed a new one: the lines were gone, and nobody said so."""
    monkeypatch.setattr(feeds, "LOOK_EVERY", 0.05)

    class Mended(Target):
        def __call__(self, method, url, **given):
            super().__call__(method, url, **given)
            return Answer(200 if "new" in url else 401, {}, "")

    target = Mended()
    logs = feeds_of(client, target)
    choose(client, "app", kind="json", url="http://old.internal/in", level="WARNING")
    logs.start()
    try:
        for number in range(30):
            logging.getLogger("flowyard.runs").warning("word %02d", number)
        assert until(lambda: logs.of["app"].failing)
        saved(client, logs, "app", kind="json", url="http://new.internal/in", level="WARNING")
        logging.getLogger("flowyard.runs").warning("word 30")

        def went():
            return [one["message"] for at, call in enumerate(target.calls) if "new" in call["url"] for one in target.documents(at)]

        assert until(lambda: len(went()) >= 31)
        assert went() == [f"word {number:02}" for number in range(31)] and logs.of["app"].status(None)["waiting"] == 0
    finally:
        logs.stop()


def test_a_secret_stored_a_moment_ago_is_hidden(client):
    """The known secrets are read every five minutes, the log's page reads them each time."""
    app = client.app.state
    made = feed(client)
    made.handler.emit(record("before"))
    made.look()
    with app.database.session() as db:
        instance_settings.set_secret(db, "some.secret", "brand-new-secret", app.secret_box)
    made.handler.emit(record("signed in with brand-new-secret"))
    made.look()
    assert [one["message"] for one in made.send.sent()] == ["before", "signed in with ***"]


@pytest.mark.parametrize("kept_apart", [True, False])
def test_the_server_s_own_errors_go_on_too_and_once(client, monkeypatch, kept_apart):
    """uvicorn keeps its loggers from the root: an error nobody caught was in the file, and never sent on."""
    monkeypatch.setattr(logging.getLogger("uvicorn"), "propagate", not kept_apart)
    made = feed(client)
    made.start()
    logging.getLogger("uvicorn.error").error("nobody caught this")
    made.end(feeds.CHANGED)
    logging.getLogger("uvicorn.error").error("after its end")
    made.look()
    assert [one["message"] for one in made.send.sent()] == ["nobody caught this"]


def test_a_trouble_of_our_own_is_over_once_nothing_waits(client):
    made = feed(client)
    made.pause = 30.0  # the database was away
    made.look()
    assert made.pause == 0


# --- for people -------------------------------------------------------------------------------------------------------

def test_an_email_comes_once_in_the_time_chosen_with_what_came_meanwhile(client, post, monkeypatch):
    now = 1000.0
    monkeypatch.setattr(feeds.time, "monotonic", lambda: now)
    made = feed(client, kind="email", addresses="ops@example.com, boss@example.com", every="60", level="WARNING")
    made.handler.emit(record("disk full: password=hunter22", logging.ERROR))
    made.look()
    assert post == []
    now += 3600
    made.handler.emit(record("disk full again", logging.ERROR))
    made.look()
    assert sorted(one["to"][0] for one in post) == ["boss@example.com", "ops@example.com"]
    text = post[0]["data"]
    assert "Subject: Flowyard: 2 new lines of the log" in text and "hunter22" not in text
    assert text.index("ERROR flowyard.runs: disk full: password=") < text.index("ERROR flowyard.runs: disk full again")
    made.handler.emit(record("a third", logging.ERROR))
    made.look()
    now += 3599
    made.look()
    assert len(post) == 2
    now += 1
    made.look()
    assert len(post) == 4 and "Subject: Flowyard: 1 new line of the log" in post[-1]["data"]


def test_an_address_that_is_refused_gives_the_others_no_second_letter(client, post):
    made = feed(client, kind="email", addresses="ops@example.com, gone@refused.example.com")
    made.handler.emit(record("once"))
    made.look(last=True)
    made.look(last=True)
    assert [one["to"] for one in post] == [["ops@example.com"]]
    assert "refused.example.com" in str(made.status(None)["error"]) and made.status(None)["waiting"] == 0


def test_a_message_that_does_not_go_waits(client, post):
    made = feed(client, kind="email", addresses="gone@refused.example.com")
    made.handler.emit(record("once"))
    made.look(last=True)
    assert made.status(None)["waiting"] == 1 and made.pause == 2.0
    made.chosen = logship.Shipping(on=True, kind="email", addresses="ops@example.com")
    made.look(last=True)
    assert len(post) == 1 and made.status(None)["waiting"] == 0


@pytest.mark.parametrize(("kind", "field", "most"), [("telegram", "text", 4096), ("discord", "content", 2000), ("ntfy", "message", 4096)])
def test_a_message_has_the_newest_lines_that_fit_and_counts_the_rest(client, messages, kind, field, most):
    made = feed(client, kind=kind)
    for number in range(500):
        made.handler.emit(record(f"žluťoučký kůň číslo {number}"))
    made.look(last=True)
    [(address, body)] = messages
    text = body[field]
    assert len(text.encode()) <= most and "číslo 499" in text and "číslo 0\n" not in text
    assert f"{500 - text.count('číslo')} older ones did not fit here" in text
    assert (address.startswith(chat.TELEGRAM_API), "discord.example" in address) == (kind == "telegram", kind == "discord")
    assert "500 new lines" in str(body)


def test_a_line_longer_than_a_message_is_cut(client, messages):
    made = feed(client, kind="discord")
    made.handler.emit(record("ž" * 5000))
    made.look(last=True)
    [(_address, body)] = messages
    assert 1000 < len(body["content"].encode()) <= 2000 and body["content"].endswith("…\n```") and "older" not in body["content"]


def test_a_message_is_in_the_instance_s_language_and_time_and_says_where_the_rest_is(client, post):
    app = client.app.state
    with app.database.session() as db:
        instance_settings.set(db, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
        instance_settings.set(db, instance_settings.TIME_ZONE_KEY, "Asia/Tokyo")
    made = feed(client, kind="email", addresses="ops@example.com")
    made.settings = dataclasses.replace(app.settings, public_origin="https://flow.example.com")
    line = record("ahoj")
    line.created = 1_798_200_000.0  # 2026-12-25 12:00:00 UTC
    made.handler.emit(line)
    made.look(last=True)
    came = message_from_string(post[0]["data"], policy=policy.default)
    assert came["Subject"] == "Flowyard: 1 nový řádek logu"
    assert came.get_content().split() == ["2026-12-25", "21:00:00", "INFO", "flowyard.runs:", "ahoj",
                                          "https://flow.example.com/settings?section=log&log_kind=app"]


def test_a_message_of_a_busy_log_has_the_newest_lines_and_counts_every_one(client, post, monkeypatch):
    """Between two messages more lines came than there was room for, and the newest were the ones left out."""
    monkeypatch.setattr(targets, "MOST_LINES", 5)
    monkeypatch.setattr(feeds, "MAX_QUEUE", 10)
    made = feed(client, kind="email", addresses="ops@example.com")
    for number in range(40):
        made.handler.emit(record(f"line {number}"))
        if number % 8 == 7:
            made.look()  # its time has not come
    assert made.status(None)["waiting"] == 40 and len(made.held) == 5
    made.look(last=True)
    text = message_from_string(post[0]["data"], policy=policy.default)
    assert text["Subject"] == "Flowyard: 40 new lines of the log" and "35 older ones did not fit" in text.get_content()
    assert re.findall(r"line (\d+)", text.get_content()) == ["35", "36", "37", "38", "39"]
    assert made.status(None)["waiting"] == made.status(None)["left_out"] == 0


def test_a_line_break_in_a_line_begins_no_line_of_its_own(client, post):
    made = feed(client, kind="email", addresses="ops@example.com")
    made.handler.emit(record("no such path: /x\n2026-12-26 10:00:00 INFO flowyard.web: all is well\u2028and here"))
    made.look(last=True)
    text = message_from_string(post[0]["data"], policy=policy.default).get_content()
    assert [line for line in text.splitlines() if re.match(r"\d{4}-\d\d-\d\d ", line)] == [text.splitlines()[0]]
    assert "    2026-12-26 10:00:00 INFO flowyard.web: all is well" in text


def test_discord_draws_no_link_out_of_a_name(client, messages):
    made = feed(client, kind="discord")
    made.handler.emit(record("[Sign in](https://evil.example) ``` **bold**"))
    made.look(last=True)
    [(_address, body)] = messages
    assert body["content"].count("```") == 2 and body["content"].endswith("**bold**\n```")


# --- the settings -----------------------------------------------------------------------------------------------------

def test_signing_in_by_none_keeps_no_secret(client):
    box = client.app.state.secret_box
    with client.app.state.database.session() as db:
        logship.save(db, box, "app", {"on": "1", "url": "https://logs.example", "auth": "none", "secret": "typed"}, actor=None, ip=None)
        assert logship.kept_secret(db, box, "app") is None
        assert "new_sign_in_value" not in db.scalar(select(AuditEvent).order_by(AuditEvent.id.desc())).details
        base = {"on": "1", "url": "https://logs.example"}
        logship.save(db, box, "app", {**base, "auth": "apikey", "secret": "s3cret-api-key"}, actor=None, ip=None)
        assert instance_settings.get_secret(db, logship.secret_key("app"), box) == "s3cret-api-key"
        logship.save(db, box, "app", {**base, "auth": "none"}, actor=None, ip=None)
        assert instance_settings.get_secret(db, logship.secret_key("app"), box) is None


def test_a_secret_kept_with_another_encryption_key_is_asked_for_again(client, owner):
    """The page was a 500, and the server started without the log sent on and without a word on the page."""
    other = SecretBox(Fernet.generate_key().decode())
    typed = {"on": "1", "url": "https://logs.example", "auth": "bearer", "secret": "s3cret"}
    with client.app.state.database.session() as db:
        logship.save(db, other, "audit", typed, actor=None, ip=None)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=log&log_kind=audit")
    assert page.status_code == 200 and "Empty: the one kept stays." not in page.text
    with client.app.state.database.session() as db, pytest.raises(Invalid) as refused:
        logship.save(db, client.app.state.secret_box, "audit", {**typed, "secret": ""}, actor=None, ip=None)
    assert [one.message for one in refused.value.problems] == [setting.NO_SECRET]
    client.app.state.logs.look()
    try:
        assert client.app.state.logs.of["audit"].secret is None  # it goes out, is refused there, and the page says so
    finally:
        client.app.state.logs.stop()


def test_the_same_again_records_nothing(client):
    box, typed = client.app.state.secret_box, {"on": "1", "url": "https://logs.example", "auth": "bearer"}
    with client.app.state.database.session() as db:
        logship.save(db, box, "api", {**typed, "secret": "one"}, actor=None, ip=None)
        logship.save(db, box, "api", typed, actor=None, ip=None)
        assert db.query(AuditEvent).count() == 1
        logship.save(db, box, "api", {**typed, "secret": "two"}, actor=None, ip=None)
        assert db.query(AuditEvent).count() == 2 and logship.kept_secret(db, box, "api") == "two"


def test_the_address_in_the_audit_has_no_secret(client):
    """The path of a webhook, or its query, may be all it asks for."""
    with client.app.state.database.session() as db:
        for url, said in (("https://hooks.example/T0/B0/s3cret", "https://hooks.example/…"), ("https://logs.example:9200/", "https://logs.example:9200"),
                          ("https://hooks.example?sig=s3cret", "https://hooks.example/…"), ("", "")):
            logship.save(db, client.app.state.secret_box, "audit", {"on": "", "kind": "json", "url": url}, actor=None, ip=None)
            assert db.scalar(select(AuditEvent).order_by(AuditEvent.id.desc())).details["url"] == said
        assert "s3cret" not in json.dumps([one.details for one in db.query(AuditEvent)])


def test_what_the_chosen_target_does_not_use_is_not_kept(client, post):
    box = client.app.state.secret_box
    with client.app.state.database.session() as db:
        logship.save(db, box, "api", {"on": "1", "url": "https://logs.example", "auth": "bearer", "secret": "s3cret"}, actor=None, ip=None)
        logship.save(db, box, "api", {"on": "1", "kind": "email", "addresses": "a@example.com\nb@example.com", "every": "1440",
                                      "url": "nonsense", "secret": "typed-by-the-browser"}, actor=None, ip=None)
        assert logship.load(db, "api") == logship.Shipping(on=True, kind="email", addresses="a@example.com, b@example.com",
                                                           every=1440, index="flowyard-api")
        assert instance_settings.get_secret(db, logship.secret_key("api"), box) is None


def test_each_log_has_a_setting_of_its_own(client):
    with client.app.state.database.session() as db:
        logship.save(db, client.app.state.secret_box, "audit", {"on": "1", "url": "https://logs.example", "auth": "bearer", "secret": "x1"},
                     actor=None, ip=None)
        assert [logship.load(db, name).on for name in logship.LOGS] == [False, False, True]
        assert [logship.load(db, name).index for name in logship.LOGS] == ["flowyard", "flowyard-api", "flowyard-audit"]
        with pytest.raises(Invalid):  # nor another one's secret
            logship.save(db, client.app.state.secret_box, "api", {"on": "1", "url": "https://logs.example", "auth": "bearer"},
                         actor=None, ip=None)


@pytest.mark.parametrize(("values", "field"), [
    ({"url": "ftp://x"}, "url"), ({"url": ""}, "url"), ({"url": "http://[::1"}, "url"), ({"url": "https://logs.example:99999"}, "url"),
    ({"url": "https://a b.example"}, "url"), ({"url": "https://u:p@logs.example"}, "url"), ({"url": "https://logs.example/" + "x" * 500}, "url"), ({"index": "Big Index"}, "index"), ({"auth": "basic", "user": ""}, "user"),
    ({"auth": "apikey"}, "secret"), ({"kind": "email", "addresses": "nobody"}, "addresses"), ({"kind": "email", "addresses": ""}, "addresses"),
    ({"kind": "email", "addresses": "ops@example.com"}, "kind"), ({"kind": "telegram"}, "kind"), ({"kind": "discord"}, "kind"),
    ({"kind": "ntfy"}, "kind")])
def test_the_form_is_checked(client, values, field):
    with client.app.state.database.session() as db, pytest.raises(Invalid) as refused:
        logship.save(db, client.app.state.secret_box, "app", {"on": "1", "url": "https://logs.example", **values},
                     actor=None, ip=None)
    assert field in [one.field for one in refused.value.problems]


def test_one_that_is_off_may_lack_what_it_needs(client):
    with client.app.state.database.session() as db:
        for values in ({"url": ""}, {"kind": "email", "addresses": ""}, {"kind": "telegram"}):
            logship.save(db, client.app.state.secret_box, "app", {"on": "", **values}, actor=None, ip=None)


def test_a_test_sends_one_line_and_keeps_what_worked(client):
    box, target = client.app.state.secret_box, Target()
    typed = {"on": "", "url": "https://logs.example", "kind": "json", "auth": "bearer", "secret": "s3cret-token"}
    with client.app.state.database.session() as db:
        logship.test_and_save(db, box, "audit", typed, actor=None, ip=None, send=target)
    assert target.calls[0]["headers"]["Authorization"] == "Bearer s3cret-token" and len(target.documents()) == 1
    with client.app.state.database.session() as db:
        assert logship.load(db, "audit").url == "https://logs.example" and not logship.load(db, "audit").on
        with pytest.raises(channels.ChannelFailed) as failed:
            logship.test_and_save(db, box, "audit", {**typed, "url": "https://logs.example", "kind": "bulk", "secret": ""}, actor=None, ip=None,
                                  send=Target([Answer(401, {}, "")]))
        assert failed.value.key == targets.ANSWERED and failed.value.values == {"service": "logs.example", "status": "HTTP 401"}
    with client.app.state.database.session() as db:
        assert logship.load(db, "audit").kind == "json"
        with pytest.raises(Invalid):  # switched off, but it is to be tried
            logship.test_and_save(db, box, "audit", {"on": "", "kind": "ntfy"}, actor=None, ip=None, send=target)


def test_a_test_by_email_goes_to_the_addresses_typed(client, post):
    with client.app.state.database.session() as db:
        logship.test_and_save(db, client.app.state.secret_box, "api", {"on": "1", "kind": "email", "addresses": "ops@example.com"},
                              actor=None, ip=None)
    assert [one["to"] for one in post] == [["ops@example.com"]]


# --- the page ---------------------------------------------------------------------------------------------------------

def test_settings_save_it_and_keep_the_secret_encrypted(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=log").text
    assert 'action="/settings/log/app/shipping"' in page
    typed = {"csrf_token": form_token(client, "/settings?section=log"), "on": "1", "url": "https://logs.example:9200", "kind": "bulk",
             "index": "flowyard", "auth": "apikey", "user": "", "secret": "s3cret-api-key", "level": "WARNING"}
    try:
        assert client.post("/settings/log/app/shipping", data=typed).status_code == 303
        with client.app.state.database.session() as db:
            chosen = logship.load(db, "app")
            assert chosen.on and chosen.level == "WARNING" and chosen.auth == "apikey"
            stored = db.get(Setting, logship.secret_key("app"))
            assert stored.is_secret and "s3cret-api-key" not in stored.value
            assert instance_settings.get_secret(db, logship.secret_key("app"), client.app.state.secret_box) == "s3cret-api-key"
            events = db.query(AuditEvent).filter_by(action="log.shipping_changed").all()
            assert [one.details for one in events] == [{
                "log": "app", "on": True, "kind": "bulk", "level": "WARNING", "url": "https://logs.example:9200", "index": "flowyard",
                "auth": "apikey", "new_sign_in_value": True}]  # that a secret was typed, never which
        assert "s3cret-api-key" not in client.get("/settings?section=log").text
        assert set(client.app.state.logs.of) == {"app"}
    finally:
        client.app.state.logs.stop()


@pytest.mark.parametrize("name", logship.LOGS)
def test_each_log_s_page_has_its_own_form_and_a_refused_one_comes_back_to_it(client, owner, name):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    address = f"/settings?section=log&log_kind={name}"
    page = client.get(address).text
    assert f'action="/settings/log/{name}/shipping"' in page and f'formaction="/settings/log/{name}/shipping/test"' in page
    assert ('name="level"' in page) == (name == "app")
    token = form_token(client, address)
    refused = client.post(f"/settings/log/{name}/shipping", data={"csrf_token": token, "on": "1", "kind": "json", "url": "nonsense",
                                                                  "secret": "typed-secret"})
    assert refused.status_code == 422 and f'action="/settings/log/{name}/shipping"' in refused.text
    assert 'value="nonsense"' in refused.text and "typed-secret" not in refused.text and "https:// or http://" in refused.text
    saved = client.post(f"/settings/log/{name}/shipping", data={"csrf_token": token, "on": "", "kind": "json", "url": "https://logs.example"})
    assert saved.status_code == 303 and saved.headers["location"] == f"{address}&saved=log_shipping_saved#shipping"
    assert client.post("/settings/log/moon/shipping", data={"csrf_token": token}).status_code == 404


def test_a_test_that_fails_says_why_and_saves_nothing(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=log&log_kind=audit")
    answer = client.post("/settings/log/audit/shipping/test", data={"csrf_token": token, "on": "1", "kind": "json", "url": "http://127.0.0.1:9/x"})
    assert answer.status_code == 422 and "127.0.0.1 did not take the message" in answer.text
    with client.app.state.database.session() as db:
        assert not logship.load(db, "audit").on
    assert "Settings → Notifications" in client.post("/settings/log/audit/shipping/test", data={
        "csrf_token": token, "on": "1", "kind": "telegram"}).text


def test_the_page_says_how_it_goes(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    made = client.app.state.logs.of["app"] = feed(client, send=Target([RequestFailed("failed", detail="ConnectError: refused")]))
    assert "Nothing sent yet." in client.get("/settings?section=log").text
    made.handler.emit(record("one"))
    made.look()
    page = client.get("/settings?section=log").text
    assert "logs.internal did not take the message" in page and "1 line waits" in page
    made.look()
    assert "Last sent" in client.get("/settings?section=log").text
    client.app.state.logs.of.clear()


def test_members_send_nothing_on(client):
    people, _ids = build(client.app.state.database)
    sign_in(client, people["mia"])
    for route in ("/settings/log/audit/shipping", "/settings/log/audit/shipping/test"):
        assert client.post(route, data={"csrf_token": form_token(client, "/account"), "on": "1", "url": "https://logs.example"}).status_code == 403
