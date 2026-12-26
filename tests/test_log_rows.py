# SPDX-License-Identifier: AGPL-3.0-or-later
"""The API log and the audit sent on from the database (plan 85): in order, each once, also over a target that is away, a
restart and more servers; and to people now and then."""
from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, insert, update

from flowyard import audit, instance_settings, logship
from flowyard.logship import feed as feeds, rows, targets
from flowyard.models import ApiRequest, AuditEvent, LogFeed, User, utcnow
from flowyard.net.client import Answer, RequestFailed
from flowyard.notifications import channels
from tests._logs import ADDRESS, Target, choose, feed, feeds_of, kept, saved, told_to_people
from tests._world import build, until

DOWN = RequestFailed("failed", detail="ConnectError: refused")


@pytest.fixture
def world(client):
    return build(client.app.state.database)


def happened(client, action="user.logout", **more):
    with client.app.state.database.session() as db:
        audit.record(db, action, **more)


def asked(client, path="/api/v1/workflows", **more):
    row = {"at": utcnow(), "key_name": "Grafana", "method": "GET", "path": path, "status": 200, "client_ip": "192.0.2.4",
           "duration_ms": 12, **more}
    with client.app.state.database.session() as db:
        db.execute(insert(ApiRequest).values(row))


def started(client, name, send, **chosen):
    """The feed as the server starts it, but without its thread."""
    made = feed(client, name, send, **chosen)
    made.start()
    return made


def begun_anew(client, name, send=None):
    """The same after Flowyard began anew."""
    made = kept(client, name, send)
    made.start()
    return made


def state(client, name="audit"):
    with client.app.state.database.session() as db:
        return db.get(LogFeed, name)


# --- to a machine -----------------------------------------------------------------------------------------------------

def test_the_audit_goes_from_now_on_in_order_and_once(client, world):
    people, ids = world
    happened(client, "user.login", details={"via": "before"})
    target = Target()
    made = started(client, "audit", target, kind="json")
    made.look()
    assert target.calls == []  # what was before
    happened(client, "workflow.saved_to_production", actor=people["mia"], target_type="workflow", target_id=ids["Invoices"],
             details={"version": 5, "title": "VAT"}, ip="192.0.2.7")
    happened(client, "user.login_failed", actor_email="who@example.com", details={"reason": "unknown"})
    made.look()
    made.look()
    assert len(target.calls) == 1
    first, second = target.documents()
    at = datetime.fromisoformat(first.pop("@timestamp"))
    assert at.tzinfo is not None and abs(at - utcnow()) < timedelta(minutes=1)
    assert first == {
        "log": "audit", "id": first["id"], "service": "flowyard", "version": first["version"], "action": "workflow.saved_to_production",
        "message": f"Mia ({people['mia'].email}): Saved to production – Workflow Invoices – version: 5 · name of the version: VAT – 192.0.2.7",
        "actor": "Mia", "actor_id": people["mia"].id, "actor_email": people["mia"].email, "target_type": "workflow",
        "target_id": str(ids["Invoices"]), "target": "Invoices", "details": '{"version": 5, "title": "VAT"}', "client_ip": "192.0.2.7"}
    assert second["actor"] == second["actor_email"] == "who@example.com" and second["target"] is None
    row = state(client)
    assert (row.after_id, row.left, row.error, row.lease_by) == (second["id"], [], None, None) and row.sent_at is not None


def test_the_api_log_goes_with_its_own_fields(client, world):
    people, _ids = world
    target = Target()
    made = started(client, "api", target)
    asked(client, owner_id=people["mia"].id, at=utcnow() - timedelta(minutes=5))  # it began before it is sent on
    asked(client, path="/api/v1/x", status=404, client_ip=None)
    made.look()
    assert target.calls[0]["url"] == ADDRESS + "/_bulk" and '{"index": {"_index": "flowyard-api", "_id": "' in target.calls[0]["body"].decode()
    first, second = target.documents()
    assert first["message"] == "GET /api/v1/workflows 200, Grafana (Mia), 192.0.2.4, 12 ms" and first["log"] == "api"
    assert {name: first[name] for name in ("key", "key_id", "owner", "method", "path", "status", "client_ip", "duration_ms")} == {
        "key": "Grafana", "key_id": None, "owner": "Mia", "method": "GET", "path": "/api/v1/workflows", "status": 200,
        "client_ip": "192.0.2.4", "duration_ms": 12}
    assert second["message"] == "GET /api/v1/x 404, Grafana, —, 12 ms" and second["owner"] is None


def test_secrets_are_masked(client, world):
    key = client.app.state.settings.secret_key
    target = Target()
    made = started(client, "audit", target)
    happened(client, "workflow.exported", target_type="workflow", target_id=9999, details={"name": f"with {key}"})
    made.look()
    assert key not in target.calls[0]["body"].decode() and "with ***" in target.documents()[0]["details"]


def test_nothing_is_written_while_nothing_waits(client, world):
    made = started(client, "audit", Target())
    written = []

    def seen(_conn, _cursor, statement, *_more):
        if not statement.lstrip().upper().startswith(("SELECT", "PRAGMA", "SET", "SHOW")):
            written.append(statement)

    engine = client.app.state.database.engine
    event.listen(engine, "before_cursor_execute", seen)
    try:
        made.look()
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert written == []


def test_a_target_that_is_away_and_a_restart_lose_nothing_and_double_nothing(client, world):
    target = Target([DOWN, DOWN])
    made = started(client, "audit", target)
    happened(client, details={"via": "one"})
    made.look()
    row = state(client)
    assert row.sent_at is None and row.lease_until is None and row.error[0] == channels.NOT_REACHED and made.pause == 2.0
    with client.app.state.database.session() as db:
        assert made.status(db)["waiting"] == 1
    happened(client, details={"via": "two"})
    made.look()
    again = begun_anew(client, "audit", target)
    happened(client, details={"via": "three"})
    again.look()
    again.look()
    assert [json.loads(one["details"])["via"] for one in target.sent(since=2)] == ["one", "two", "three"]
    assert state(client).error is None


def test_a_number_given_before_and_written_after_is_not_passed_over(client, world):
    """PostgreSQL gives a number when a row is added, and others see the row when its transaction ends."""
    target = Target()
    made = started(client, "audit", target)
    happened(client)
    made.look()
    last = state(client).after_id

    def write(number):
        with client.app.state.database.session() as db:
            db.execute(insert(AuditEvent).values(id=number, at=utcnow(), action="user.login", details={"number": number}))

    write(last + 3)
    made.look()
    assert (state(client).after_id, state(client).left) == (last + 3, [last + 1, last + 2])
    made.look()
    write(last + 2)
    made.look()
    assert [one["id"] for one in target.sent()[1:]] == [last + 3, last + 2]
    assert (state(client).after_id, state(client).left) == (last + 3, [last + 1])  # that one was taken back


def test_numbers_that_never_come_do_not_pile_up(client, world, monkeypatch):
    monkeypatch.setattr(rows, "MOST_LEFT", 3)
    target = Target()
    made = started(client, "audit", target)
    first = state(client).after_id
    for number in (first + 5000, first + 9000):
        with client.app.state.database.session() as db:
            db.execute(insert(AuditEvent).values(id=number, at=utcnow(), action="user.login", details={}))
        made.look()
    assert state(client).left == [first + 8997, first + 8998, first + 8999] and len(target.sent()) == 2


def test_of_a_bulk_taken_in_part_the_busy_ones_go_again_and_the_refused_are_counted(client, world):
    codes = [{"index": {"status": 201}}, {"index": {"status": 429}}, {"index": {"status": 400}}]
    target = Target([Answer(200, {}, json.dumps({"errors": True, "items": codes}))])
    made = started(client, "audit", target)
    for word in ("taken", "busy", "refused"):
        happened(client, details={"via": word})
    made.look()
    row = state(client)
    assert (row.refused, len(row.left)) == (1, 1) and row.error[0] == targets.TOOK_A_PART
    made.look()
    row = state(client)
    assert [json.loads(one["details"])["via"] for one in target.documents()] == ["busy"] and (row.left, row.error) == ([], None)
    ids = [json.loads(line)["index"]["_id"] for call in target.calls for line in call["body"].decode().splitlines()[::2]]
    assert ids[3] == ids[1] and len(set(ids)) == 3  # the same document, whatever became of the first try


def test_many_that_wait_go_a_batch_after_another_at_once(client, world, monkeypatch):
    monkeypatch.setattr(feeds, "BATCH", 2)
    target = Target()
    made = started(client, "audit", target)
    for number in range(5):
        happened(client, details={"number": number})
    made.look()
    assert [len(target.documents(at)) for at in range(3)] == [2, 2, 1]


def test_rows_that_went_meanwhile_leave_the_lease_free(client, world, monkeypatch):
    target = Target()
    made = started(client, "api", target)
    asked(client)
    monkeypatch.setattr(made, "read", lambda _db, _numbers: [])  # the log was put aside just now
    made.look()
    assert target.calls == [] and state(client, "api").lease_until is None and made.pause == 0


# --- of more servers one ----------------------------------------------------------------------------------------------

def test_only_one_server_sends_at_a_time(client, world, monkeypatch):
    happened(client)
    others = []

    class Slow(Target):
        def __call__(self, method, url, **given):
            others.append(second.take(last=False))
            return super().__call__(method, url, **given)

    target, idle = Slow(), Target()
    first, second = started(client, "audit", target), started(client, "audit", idle)
    happened(client)
    first.look()
    assert others == [None] and len(target.calls) == 1 and idle.calls == []
    second.look()
    assert idle.calls == []


@pytest.mark.parametrize(("by", "until", "goes"), [("another-host:1", 5, False), ("another-host:1", -1, True)])
def test_a_server_that_went_away_while_it_sent_holds_the_others_for_a_while(client, world, by, until, goes):
    target = Target()
    made = started(client, "audit", target)
    happened(client)
    with client.app.state.database.session() as db:
        db.execute(update(LogFeed).values(lease_by=by, lease_until=utcnow() + timedelta(minutes=until)))
    made.look()
    assert (len(target.calls) == 1) is goes


def test_this_server_begun_anew_takes_its_lease_back_at_once(client, world):
    target = Target()
    made = started(client, "audit", target)
    happened(client)
    host = rows.HOST
    with client.app.state.database.session() as db:
        db.execute(update(LogFeed).values(lease_by=f"{host}:00000000", lease_until=utcnow() + timedelta(minutes=9)))
    made.look()
    assert target.calls == []
    begun_anew(client, "audit", target).look()
    assert len(target.calls) == 1


# --- turned off, sent elsewhere ---------------------------------------------------------------------------------------

@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(feeds, "LOOK_EVERY", 0.05)


def test_the_audit_s_last_word_is_who_turned_it_off(client, world, quick):
    people, _ids = world
    app, target = client.app.state, Target()
    logs = feeds_of(client, target)
    choose(client, "audit", kind="json")
    logs.start()
    try:
        happened(client, "user.login")
        assert until(lambda: len(target.sent()) == 1)
        with app.database.session() as db:
            logship.save(db, app.secret_box, "audit", {"on": "", "kind": "json", "url": ADDRESS}, actor=db.get(User, people["mia"].id), ip=None)
            going = logs.of["audit"]
            logs.keep(db, "audit")
        going.join()
        last = target.sent()[-1]
        assert last["action"] == "log.shipping_changed" and last["actor"] == "Mia" and '"on": false' in last["details"]
        assert logs.of == {}
        happened(client, "user.logout")  # nobody hears that
        saved(client, logs, "audit", kind="json")
        happened(client, "user.login", details={"via": "again"})
        assert until(lambda: "again" in str(target.sent()[-1]))
        assert "user.logout" not in [one["action"] for one in target.sent()]
    finally:
        logs.stop()


def test_sent_elsewhere_it_goes_on_from_where_it_was(client, world):
    old, new = Target([DOWN] * 9), Target()
    made = started(client, "audit", old, kind="json")
    happened(client, details={"via": "one"})
    made.look()
    other = started(client, "audit", new, kind="json", url="http://other.internal/in")
    made.look(last=True)  # the old one does not even take its last word
    other.look()
    assert [one["action"] for one in new.sent()] == ["user.logout", "log.shipping_changed"]
    assert state(client).left == []


def test_an_end_told_too_late_does_not_touch_a_new_beginning(client, world):
    class Interrupted(Target):
        def __call__(self, method, url, **given):
            choose(client, "audit", on="")
            choose(client, "audit")
            started(client, "audit", Target())
            return super().__call__(method, url, **given)

    made = started(client, "audit", Interrupted())
    happened(client)
    made.look()
    assert state(client).sent_at is None


def test_a_feed_begun_while_the_database_was_busy_begins_at_its_next_look(client, world, monkeypatch):
    """It stayed without its thread: the page said "Nothing sent yet.", and saving the same again changed nothing."""
    target = Target()
    choose(client, "audit", kind="json")
    logs = feeds_of(client, target)
    with monkeypatch.context() as busy:
        busy.setattr(rows, "added", lambda *_given: (_ for _ in ()).throw(RuntimeError("database is locked")))
        logs.start()
        assert until(lambda: logs.of["audit"].pause)
    try:
        assert until(lambda: happened(client) or target.sent(), seconds=15)
    finally:
        logs.stop()


@pytest.mark.parametrize("kind", ["json", "ntfy"])
def test_a_busy_log_turned_off_ends_with_what_was_there(client, world, messages, monkeypatch, kind):
    """It went on as long as each look found a new row, and people got one message after another."""
    made = started(client, "audit", Target(), kind=kind)
    for _ in range(3):
        happened(client)
    with client.app.state.database.session() as db:
        made.end(feeds.CHANGED, made.newest(db))
    happened(client, "user.login")
    note = made.note
    monkeypatch.setattr(made, "note", lambda *given: happened(client, "user.login") or note(*given))  # the next one is there already
    made.look(last=True)
    if kind == "json":
        assert [one["action"] for one in made.send.sent()] == ["user.logout"] * 3
    else:
        assert len(messages) == 1 and "3 new events" in str(messages)


def test_the_new_target_begins_once_the_old_one_had_its_last(client, world, quick):
    """Both at once: which of them got what came before the change was a matter of luck, who changed it too."""
    held, asked = threading.Event(), threading.Event()

    class Slow(Target):
        def __call__(self, method, url, **given):
            if "old" in url:
                asked.set()
                held.wait(10)
            return super().__call__(method, url, **given)

    target = Slow()
    choose(client, "audit", kind="json", url="http://old.internal/in")
    logs = feeds_of(client, target)
    logs.start()
    try:
        happened(client, "user.login")
        assert asked.wait(10)
        saved(client, logs, "audit", kind="json", url="http://new.internal/in")
        happened(client, "user.logout")
        time.sleep(0.5)
        assert target.calls == []
        held.set()
        assert until(lambda: "user.logout" in str(target.sent()))
        went = [(call["url"].split(".")[0], one["action"]) for at, call in enumerate(target.calls) for one in target.documents(at)]
        assert went == [("http://old", "user.login"), ("http://old", "log.shipping_changed"), ("http://new", "user.logout")]
    finally:
        held.set()
        logs.stop()


@pytest.fixture
def two(client, quick, monkeypatch):
    """Two servers of one database, and what each sent."""
    monkeypatch.setattr(logship, "WATCH_EVERY", 0.05)
    servers = [feeds_of(client, Target()) for _ in range(2)]
    for one in servers:
        one.start()
    yield servers
    for one in servers:
        one.stop()


def test_a_change_on_one_server_reaches_the_other(client, world, two):
    """It went on to the old address, also after it was turned off, until it was started anew."""
    here, there = two
    saved(client, here, "audit", kind="json", url="http://old.internal/in")
    saved(client, here, "app", kind="json")
    assert until(lambda: set(there.of) == {"audit", "app"})
    happened(client, "user.login")
    assert until(lambda: "user.login" in str(here.send.sent() + there.send.sent()))
    saved(client, here, "audit", kind="json", url="http://new.internal/in")
    before = len(there.send.calls)
    for _ in range(20):
        happened(client, "user.logout")
        time.sleep(0.02)
    assert until(lambda: str(here.send.sent() + there.send.sent()).count("user.logout") == 20)
    assert until(lambda: there.of["audit"].chosen.url == "http://new.internal/in")
    assert not [call for call in there.send.calls[before:] if "old" in call["url"]]
    saved(client, here, "audit", kind="json", on="")
    assert until(lambda: set(there.of) == {"app"})
    assert str(there.send.sent()).count('"on": false') == 0  # the last word is the server's where it was turned off


def test_a_place_that_could_not_be_noted_is_no_lock_of_its_own(client, world, monkeypatch):
    """Its own lease held it for ten minutes."""
    target = Target()
    made = started(client, "audit", target)
    happened(client)
    with monkeypatch.context() as away:
        away.setattr(made, "_write", lambda *_given, **_more: (_ for _ in ()).throw(RuntimeError("the database is away")))
        made.look()
    assert len(target.calls) == 1 and made.pause == 2.0
    made.look()
    assert len(target.calls) == 2 and state(client).lease_by is None  # nobody knew it had gone: twice rather than never
    made.look()
    assert len(target.calls) == 2 and made.pause == 0


def test_while_the_lines_are_read_others_write(client, world, messages):
    """On SQLite one transaction writes at a time: the lease was taken in the one that read 2000 events, and requests with an
    API key found no moment to be written in."""
    made = started(client, "audit", None, kind="ntfy")
    happened(client)
    read, wrote = made.read, []

    def reading(db, numbers):
        with client.app.state.database.quick_session() as other:
            audit.record(other, "user.login")
        wrote.append(True)
        return read(db, numbers)

    made.read = reading
    assert made.take(last=True).count == 1 and wrote == [True]


def test_the_lease_of_an_email_is_as_long_as_its_addresses(client, world):
    made = started(client, "audit", None, kind="email", addresses="a@example.com, b@example.com, c@example.com, d@example.com, e@example.com", on="")
    happened(client)
    made._message, held = (lambda _db, feed, _last: held.append(feed.lease_until)), []
    made.take(last=True)
    assert held[0] - utcnow() > timedelta(minutes=19)


# --- to people --------------------------------------------------------------------------------------------------------

@pytest.fixture
def messages(client, monkeypatch):
    return told_to_people(client, monkeypatch)


def later(client, name="audit", **ago):
    """As if the feed had begun and sent so long ago."""
    with client.app.state.database.session() as db:
        row = db.get(LogFeed, name)
        row.since -= timedelta(**ago)
        row.sent_at = row.sent_at and row.sent_at - timedelta(**ago)


def test_a_message_comes_once_in_the_time_chosen_also_over_a_restart(client, world, messages):
    people, ids = world
    with client.app.state.database.session() as db:
        instance_settings.set(db, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
        instance_settings.set(db, instance_settings.TIME_ZONE_KEY, "Asia/Tokyo")
    made = started(client, "audit", None, kind="ntfy", every="60")
    happened(client, "workflow.renamed", actor=people["mia"], target_type="workflow", target_id=ids["Invoices"],
             details={"from": "Bills", "to": "Invoices"}, ip="192.0.2.7")
    made.look()
    assert messages == []
    later(client, minutes=61)
    made.look()
    [(_address, one)] = messages
    assert one["title"] == "Flowyard: 1 nová událost v audit logu"
    when, _space, said = one["message"].partition(" Mia (")
    assert abs(datetime.fromisoformat(when + "+09:00") - datetime.now(UTC)) < timedelta(minutes=1)
    assert said == f"{people['mia'].email}): Workflow přejmenováno – Workflow Invoices – Bills → Invoices – 192.0.2.7"
    happened(client)
    begun_anew(client, "audit").look()
    assert len(messages) == 1
    later(client, minutes=61)
    begun_anew(client, "audit").look()
    assert [one["title"] for _address, one in messages] == ["Flowyard: 1 nová událost v audit logu"] * 2


def test_a_message_counts_all_and_has_the_newest(client, world, messages, monkeypatch):
    monkeypatch.setattr(targets, "MOST_LINES", 2)
    made = started(client, "api", None, kind="ntfy")
    for number in range(5):
        asked(client, path=f"/api/v1/{number}")
    made.look(last=True)
    [(_address, one)] = messages
    assert one["title"] == "Flowyard: 5 new requests with an API key" and "3 older ones did not fit here" in one["message"]
    assert "/api/v1/3 200" in one["message"] and "/api/v1/4 200" in one["message"] and "/api/v1/2" not in one["message"]
    row = state(client, "api")
    assert row.left == []
    made.look(last=True)
    assert len(messages) == 1


def test_a_channel_that_is_not_set_any_more_loses_nothing(client, world):
    made = started(client, "audit", None, kind="email", addresses="ops@example.com", on="")
    before = state(client).after_id
    happened(client)
    made.look(last=True)  # no mail server
    row = state(client)
    assert row.error[0] == channels.NO_MAIL_SERVER and (row.sent_at, row.after_id) == (None, before) and row.lease_until is None
    with client.app.state.database.session() as db:
        assert made.status(db)["waiting"] == 1
