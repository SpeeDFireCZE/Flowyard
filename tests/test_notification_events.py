# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 31, Task 4 (spec 2026-12-04 tasks and notifications, §4; the owner, 4. 12.: only the instance's own troubles,
which a step Notify in a workflow cannot see; a run that fails tells of it through its own Notify): a secret store
failing, sign-in through LDAP or SSO not working, the instance's mail server failing, Email received not reading its
mailbox, a maintenance task failing. Only on a change (the first failure, and "works again"), in texts an admin may
change, with their variables."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from flowyard import mail, tasks
from flowyard.models import OidcProvider, Workflow, utcnow
from flowyard.notifications import channels, events
from flowyard.watch import Watch
from tests._world import build
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login
from tests.fakes import smtp


CALM = events.CALM


@pytest.fixture(autouse=True)
def told_at_once(monkeypatch):
    """What works again is told at once, but where a test asks how long it has to work first."""
    monkeypatch.setattr(events, "CALM", timedelta(0))


@pytest.fixture
def sent(client, monkeypatch):
    """The messages, as send_all got them."""
    got = []
    monkeypatch.setattr(channels, "send_all", lambda database, box, title, text: got.append((title, text)) or {})
    return got


def test_a_stuck_step_is_told_once_and_is_over_when_nobody_says_it_any_more(client, sent, monkeypatch):
    """Plan 98: its server may have been started again, and knows nothing of it."""
    moment = [utcnow()]
    monkeypatch.setattr(events, "CALM", CALM)
    monkeypatch.setattr(events, "utcnow", lambda: moment[0])
    people, ids = build(client.app.state.database)

    def minute(*stuck):
        moment[0] += timedelta(minutes=1)
        with client.app.state.database.session() as db:
            for run_id in stuck:
                events.step_stuck(db, ids["Invoices"], run_id, "Export")
            events.look_again(db)
        events.flush()

    for run_id in (7, 7, 8, 8, 8, 8, 8, 8, 9):  # one after another of its runs, for longer than CALM
        minute(run_id)
    assert len(sent) == 1 and sent[0][0] == "Flowyard: a step of Invoices got stuck"
    assert "The step Export of Invoices (Finance)" in sent[0][1] and sent[0][1].endswith(f"/workflows/{ids['Invoices']}/runs/7")
    for _minute in range(4):
        minute()
    assert len(sent) == 1
    minute()
    assert len(sent) == 2 and sent[1][0] == "Flowyard: the stuck step of Invoices is gone" and "Export" in sent[1][1]
    for _minute in range(9):
        minute()
    assert len(sent) == 2
    minute(10)
    assert len(sent) == 3 and sent[2][1].endswith("/runs/10")


def test_a_notice_says_whose_a_personal_project_is(client, sent):
    """It said "()": such a project has no name of its own."""
    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        events.step_stuck(db, ids["Notes"], 3, "Export")
        owner = db.get(Workflow, ids["Notes"]).project.owner.name
    events.flush()
    assert f"The step Export of Notes (Personal: {owner})" in sent[0][1]


def test_a_store_that_fails_now_and_then_is_told_of_once(client, sent, monkeypatch):
    """Every third look failing made a failure and a recovery each time, on every channel, day and night (audit of 24. 12.
    2026): it works again once it did not fail for a while."""
    moment = [utcnow()]
    monkeypatch.setattr(events, "CALM", CALM)
    monkeypatch.setattr(events, "utcnow", lambda: moment[0])
    monkeypatch.setattr(events, "KNOWN_SECONDS", 0.0)
    monkeypatch.setattr(events, "PENDING_SECONDS", 0.0)

    def look(failing):
        moment[0] += timedelta(minutes=1)
        events.record_apart("store", "store:1", failing, {"store": "Vault", "error": "x"})
        events.flush()

    for number in range(30):
        look(number % 3 == 0)
    assert [title for title, _text in sent] == ["Flowyard: the secret store Vault fails"]
    for _minute in range(5):
        look(False)
    assert len(sent) == 2 and "works again" in sent[1][0]


def test_what_is_mended_soon_is_told_of_and_so_is_its_next_failure(client, sent, monkeypatch):
    """Mended within five minutes it stayed "failing": nobody heard that it works, nor that the backup failed the next night
    and every night after it."""
    clock, watcher = [utcnow()], Watch(client.app.state.database, client.app.state.settings, probe=lambda: 0.0)
    monkeypatch.setattr(events, "CALM", CALM)
    monkeypatch.setattr(events, "utcnow", lambda: clock[0])

    def told_after(minutes, failing=None):
        """What is told when it fails or works so many minutes later; None: nobody asks it, only the watch goes round."""
        clock[0] += timedelta(minutes=minutes)
        events.SENDER.known.clear()
        sent.clear()
        if failing is not None:
            events.record_apart("task", "task:backup", failing, {"task": "Backup", "error": "disk full" if failing else ""})
            events.flush()
        watcher.round()
        events.flush()
        return [title for title, _text in sent]

    fails, works = (events.EVENTS["task"].failed_title.format(task="Backup"),
                    events.EVENTS["task"].recovered_title.format(task="Backup"))
    assert told_after(0, True) == [fails]  # Monday at three
    assert told_after(3, False) == []  # an admin made room and ran it again
    assert told_after(1) == [] and told_after(1) == [works] and told_after(1) == []
    assert told_after(24 * 60, True) == [fails] and told_after(24 * 60, True) == []
    assert told_after(1, False) == [] and told_after(1, True) == [] and told_after(9) == []  # it failed again: nothing to say
    assert told_after(1, False) == [works]


def test_two_processes_send_one_change_once(client):
    database = client.app.state.database
    with database.session() as one, database.session() as other:
        first = events.changed(one, "task:backup", True, "task", {})
        one.commit()
        second = events.changed(other, "task:backup", True, "task", {})
    assert (first, second) == (True, False)


def test_a_task_that_fails_and_works_again(client, owner, sent, monkeypatch):
    from flowyard import backups

    def broken(*_args, **_kwargs):
        raise backups.BackupFailed(backups.UNREADABLE, {"output": "disk full"})

    monkeypatch.setitem(tasks.TASKS, "runs_upkeep", replace(tasks.TASKS["runs_upkeep"], run=broken))
    database, settings = client.app.state.database, client.app.state.settings
    tasks.run(database, settings, "runs_upkeep", owner_id="t1")
    tasks.run(database, settings, "runs_upkeep", owner_id="t2")  # the same state: nothing new
    events.flush()
    assert len(sent) == 1 and "Upkeep of runs" in sent[0][0] and "disk full" in sent[0][1]
    monkeypatch.undo()
    monkeypatch.setattr(events, "CALM", timedelta(0))
    monkeypatch.setattr(channels, "send_all", lambda database, box, title, text: sent.append((title, text)) or {})
    tasks.run(database, settings, "runs_upkeep", owner_id="t3")
    tasks.run(database, settings, "backup", owner_id="t4")  # a task that never failed: nothing to say
    events.flush()
    assert len(sent) == 2 and "Upkeep of runs" in sent[1][0]


def test_a_mailbox_that_cannot_be_read(client, sent):
    from flowyard.models import MailState
    from flowyard.runs import mailboxes
    from flowyard.runs.start import Start
    from tests._world import build

    _people, ids = build(client.app.state.database)
    database = client.app.state.database
    with database.session() as db:
        state = MailState(workflow_id=ids["Invoices"], node_id="m", environment="production", signature="s",
                          place="p", next_look_at=utcnow())
        db.add(state)
        db.flush()
        state_id = state.id
    look = {"id": state_id, "at": utcnow(), "start": Start(ids["Invoices"], "production", {"id": "m", "name": "Mail in"}, 1, 1)}
    mailboxes._said(database, look, "LOGIN failed")
    mailboxes._said(database, look, "LOGIN failed")
    events.flush()
    assert len(sent) == 1 and "Mail in" in sent[0][1] and "LOGIN failed" in sent[0][1]
    mailboxes._said(database, look, None)
    events.flush()
    assert len(sent) == 2


def test_a_secret_store_that_fails_and_answers_again(client, sent):
    from flowyard.secrets import base, values

    answers = []

    class Store:
        name = "Vault of ops"

        def read(self, environment, ref):
            if not answers:
                raise base.StoreFailed(base.TOO_BIG, name=self.name)
            return base.Secret(ref, frozenset(), None, "value")

    with pytest.raises(base.StoreFailed):
        values._read(("b",), 7, Store(), "production", "a/b", 1)
    answers.append(True)
    values._read((7, "c"), 7, Store(), "production", "a/c", 1)
    events.flush()
    assert [("Vault of ops" in title) for title, _text in sent] == [True, True]


def test_sign_in_through_ldap_that_does_not_answer(make_client, sent, monkeypatch):
    from flowyard.auth import ldap
    from tests.test_login_sources import post, site

    client, _ids = site.__wrapped__(make_client)

    class Silent:
        def find_user(self, username):
            raise ldap.Unavailable("no answer")

    real = ldap.directory_for
    monkeypatch.setattr(ldap, "directory_for", lambda *args: Silent())
    post(client, "lena", "lena-demo-password")
    post(client, "lena", "lena-demo-password")
    events.flush()
    assert len(sent) == 1 and "LDAP" in sent[0][0] and "no answer" in sent[0][1]
    monkeypatch.setattr(ldap, "directory_for", real)
    post(client, "lena", "wrong-1")  # the directory answers: a wrong password is no trouble of the instance
    events.flush()
    assert len(sent) == 2 and "LDAP" in sent[1][0]


def test_sso_whose_provider_does_not_answer(make_client, sent, monkeypatch):
    from flowyard.auth import oidc
    from flowyard.web import auth_oidc

    client = make_client(public_origin="https://flowyard.example.test")
    with client.app.state.database.session() as db:
        provider = OidcProvider(name="Staff SSO", issuer="https://idp.example.test/staff", client_id="flowyard",
                                enabled=True)
        db.add(provider)
        db.flush()
        provider_id = provider.id

    def down(*_args, **_kwargs):
        raise oidc.Unavailable("the discovery did not answer: ConnectError")

    monkeypatch.setattr(oidc, "authorization_url", down)
    client.get(f"/auth/oidc/{provider_id}/start")
    events.flush()
    assert len(sent) == 1 and "Staff SSO" in sent[0][0]
    # a code the provider refuses (anyone may send one) is no sign that it is down
    assert not auth_oidc.provider_down(oidc.Unavailable("the token endpoint answered 400: bad code", status=400,
                                                        source="token endpoint"))
    assert auth_oidc.provider_down(oidc.Unavailable("the token endpoint answered 503: down", status=503))
    assert auth_oidc.provider_down(oidc.Unavailable("the token endpoint did not answer: ConnectError"))


def test_the_instance_s_mail_server_that_fails_and_works_again(client, owner, sent):
    box = client.app.state.secret_box
    with client.app.state.database.session() as db:
        mail.save(db, db.merge(owner[0]), {"host": "127.0.0.1", "port": "1", "security": "none",
                                           "sender": "flowyard@example.com"}, box=box, ip=None)
    with client.app.state.database.session() as db, pytest.raises(mail.MailFailed):
        mail.deliver(db, mail.Letter("ops@example.com", "Hi", "x"), box=box)
    events.flush()
    assert len(sent) == 1
    smtp.RECEIVED.clear()
    running, port = smtp.start()
    try:
        with client.app.state.database.session() as db:
            mail.save(db, db.merge(owner[0]), {"host": "127.0.0.1", "port": str(port), "security": "none",
                                               "sender": "flowyard@example.com"}, box=box, ip=None)
            mail.deliver(db, mail.Letter("ops@example.com", "Hi", "x"), box=box)
    finally:
        running.shutdown()
        running.server_close()
    events.flush()
    assert len(sent) == 2


def test_the_texts_are_an_admin_s_with_their_variables(client, sent):
    with client.app.state.database.session() as db:
        events.save_texts(db, "store", {"failed_title": "{store} is down {unknown}", "failed_text": "{error}",
                                        "recovered_title": "", "recovered_text": ""}, actor=None, ip=None)
    events.record_apart("store", "store:1", True, {"store": "Vault", "error": "Boom {x}"})
    events.flush()
    assert sent[-1] == ("Vault is down {unknown}", "Boom {x}")  # an unknown one stays; a value's braces too
    with client.app.state.database.session() as db:
        events.reset_texts(db, "store", actor=None, ip=None)
        events.set_on(db, "store", False, actor=None, ip=None)
    events.record_apart("store", "store:1", False, {"store": "Vault"})
    events.flush()
    assert len(sent) == 1  # off: no message, though the state still follows


def test_settings_changes_the_texts(client, owner, sent):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=notifications").text
    assert page.count("data-event=") == len(events.EVENTS) == 8 and "{store}" in page
    assert "data-watched" not in page  # the owner: a run tells of itself through its own Notify
    token = form_token(client, "/settings?section=notifications")
    saved = client.post("/settings/notifications/events/store", data={
        "csrf_token": token, "on": "1", "failed_title": "Down: {store}", "failed_text": "{error}",
        "recovered_title": "Up: {store}", "recovered_text": "ok"})
    assert saved.status_code == 303
    events.record_apart("store", "store:2", True, {"store": "Vault", "error": "x"})
    events.flush()
    assert sent[-1][0] == "Down: Vault"
    reset = client.post("/settings/notifications/events/store/reset", data={"csrf_token": token})
    assert reset.status_code == 303
    assert client.post("/settings/notifications/events/run", data={"csrf_token": token}).status_code == 404


# The review of plan 31: what makes notifications flap, hides a change, or loses one.

def test_ldap_an_empty_password_or_ldap_off_says_nothing_of_the_directory(make_client, sent, monkeypatch):
    """I1: the directory is never asked for an empty password; that is no sign it works again."""
    from flowyard.auth import ldap
    from tests.test_login_sources import post, site

    client, _ids = site.__wrapped__(make_client)

    class Silent:
        def find_user(self, username):
            raise ldap.Unavailable("no answer")

    monkeypatch.setattr(ldap, "directory_for", lambda *args: Silent())
    post(client, "lena", "lena-demo-password")
    for _ in range(2):
        post(client, "lena", "")  # anybody may send this
    events.flush()
    assert len(sent) == 1


def test_sso_works_is_told_by_a_sign_in_only_and_a_refused_code_is_no_outage(make_client, sent, monkeypatch):
    """I2, M9."""
    from flowyard.auth import oidc
    from flowyard.web import auth_oidc

    client = make_client(public_origin="https://flowyard.example.test")
    with client.app.state.database.session() as db:
        provider = OidcProvider(name="Staff SSO", issuer="https://idp.example.test/staff", client_id="flowyard",
                                enabled=True)
        db.add(provider)
        db.flush()
        provider_id = provider.id
    with client.app.state.database.session() as db:
        events.changed(db, f"signin:oidc:{provider_id}", True, "signin", {})  # it failed before
    monkeypatch.setattr(oidc, "authorization_url", lambda *args, **kwargs: "https://idp.example.test/auth")
    client.get(f"/auth/oidc/{provider_id}/start")  # a cached discovery proves nothing
    events.flush()
    assert sent == []
    assert not auth_oidc.provider_down(oidc.Unavailable("bad code", status=400, source="token endpoint"))
    assert auth_oidc.provider_down(oidc.Unavailable("invalid_client", status=401, source="token endpoint"))
    assert auth_oidc.provider_down(oidc.Unavailable("no discovery", status=404, source="discovery"))


def test_a_secret_of_its_own_that_fails_is_no_outage_of_the_store(client, sent):
    """I3: a deleted secret, a path it may not read: the store answered."""
    from flowyard.secrets import base, values

    said = [base.StoreFailed(base.GONE, secret="a/b", name="Vault of ops"),
            base.StoreFailed(base.DENIED, name="Vault of ops"),
            base.StoreFailed(base.SAID, name="Vault of ops", status=404, detail="no"),
            base.StoreFailed(base.SAID, name="Vault of ops", status=503, detail="down")]

    class Store:
        name = "Vault of ops"

        def read(self, environment, ref):
            raise said.pop(0)

    for ref in ("a", "b", "c"):
        with pytest.raises(base.StoreFailed):
            values._read((8, ref), 8, Store(), "production", ref, 1)
    events.flush()
    assert sent == []
    with pytest.raises(base.StoreFailed):
        values._read(("d",), 8, Store(), "production", "d", 1)
    events.flush()
    assert len(sent) == 1 and "Vault of ops" in sent[0][0]  # the 503 only


def test_a_change_another_process_made_is_seen_again(client, sent, monkeypatch):
    """I4: what this process knows expires, so the database decides again."""
    monkeypatch.setattr(events, "KNOWN_SECONDS", 0)
    events.record_apart("store", "store:9", True, {"store": "V", "error": "x"})
    events.flush()
    with client.app.state.database.session() as db:  # another process: it works again
        events.changed(db, "store:9", False, "store", {})
    events.record_apart("store", "store:9", True, {"store": "V", "error": "x"})
    events.flush()
    assert len(sent) == 2


def test_a_state_is_forgotten_with_its_store(client, sent):
    """I6: a new store with an old id starts from nothing."""
    from flowyard.models import NotificationState

    with client.app.state.database.session() as db:
        events.changed(db, "store:5", True, "store", {})
        events.forget(db, "store:5")
        assert db.get(NotificationState, "store:5") is None


def test_a_savepoint_sends_nothing_before_the_commit(client, sent):
    """M7."""
    with client.app.state.database.session() as db:
        events.record(db, "store", "store:11", True, {"store": "V", "error": "x"})
        with db.begin_nested():
            pass
        db.rollback()
    events.flush()
    assert sent == []


def test_a_refused_recipient_is_no_outage_of_the_mail_server(client, owner, sent):
    """M8."""
    box = client.app.state.secret_box
    smtp.RECEIVED.clear()
    running, port = smtp.start()
    try:
        with client.app.state.database.session() as db:
            events.changed(db, "mail", True, "mail", {})  # it failed before
            mail.save(db, db.merge(owner[0]), {"host": "127.0.0.1", "port": str(port), "security": "none",
                                               "sender": "flowyard@example.com"}, box=box, ip=None)
        with client.app.state.database.session() as db, pytest.raises(mail.MailFailed):
            mail.deliver(db, mail.Letter("x@refused.example.com", "Hi", "x"), box=box)
    finally:
        running.shutdown()
        running.server_close()
    events.flush()
    assert len(sent) == 1 and "again" in sent[0][0].lower()  # the server answered: it works


def test_a_task_switched_on_waits_for_its_next_slot(client):
    """M16: turning Rotate the logs on at noon does not rotate them at noon."""
    database = client.app.state.database
    tasks.claim(database, "log_rotation", "seen", utcnow().replace(year=2020))  # known for long
    tasks.finish(database, "log_rotation", "seen", "ok", "x", {})
    with database.session() as db:
        tasks.save_schedule(db, "log_rotation", {"on": "1", "every": "hours", "hours": "1", "at": "00:00"},
                            actor=None, ip=None)
    with database.session() as db:
        assert not tasks.due(db, "log_rotation", utcnow())


def test_saving_the_default_texts_keeps_them_following_the_language(client):
    """M13."""
    from flowyard import instance_settings

    with client.app.state.database.session() as db:
        for name in events.EVENTS:
            shown = {part: text.replace("\n", "\r\n") for part, text in events.texts(db, name).items()}  # as a browser sends it
            events.save_texts(db, name, shown, actor=None, ip=None)
            assert [part for part in events.PARTS if instance_settings.get(db, f"notifications.text.{name}.{part}")] == []


def test_a_stop_sends_what_waits(client, sent):
    """M15."""
    events.record_apart("store", "store:12", True, {"store": "V", "error": "x"})
    events.stop()
    assert len(sent) == 1
