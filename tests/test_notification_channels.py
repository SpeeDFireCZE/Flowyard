# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 31, Task 3 (spec 2026-12-04 tasks and notifications, §3): the instance's notifications go through the channels
an admin sets in Settings → Notifications: e-mail (through Settings → Email), Telegram, Discord and ntfy; each on or
off, with Test and save; their secrets encrypted and never shown again."""
from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import select

from flowyard import mail
from flowyard.models import AuditEvent, Setting
from flowyard.nodes.services import chat
from flowyard.notifications import channels, events
from flowyard.projects import Invalid
from flowyard.secret_box import SecretBox
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login
from tests.fakes import smtp
from tests.fakes.http import Handler, serving

TOKEN = "123456:ABC-secret_token_0123456789abcdefgh"
HOOK_SECRET = "hook-secret-part-0123456789"
NTFY_TOKEN = "tk_secret_ntfy_token_1234567890"
SEEN: list[dict] = []


class _Service(Handler):
    def do_POST(self):  # noqa: N802
        raw = self.content()
        SEEN.append({"path": self.path, "body": raw.decode(), "headers": self.lowered()})
        status = 500 if "broken" in self.path else 200
        self.answer(status, {"ok": status == 200, "result": {}, "id": "1", "description": "down"})


@pytest.fixture
def service(monkeypatch):
    with serving(_Service) as address:
        address = f"http://{address}"
        monkeypatch.setattr(chat, "TELEGRAM_API", address)
        SEEN.clear()
        yield address


@pytest.fixture
def smtp_server():
    smtp.RECEIVED.clear()
    found, port = smtp.start()
    yield port
    found.shutdown()
    found.server_close()


def save(client, owner, channel, **values):
    with client.app.state.database.session() as db:
        return channels.save(db, client.app.state.secret_box, channel, values, actor=db.merge(owner[0]), ip=None)


def test_every_channel_sends_and_says_so(client, owner, service, smtp_server):
    box = client.app.state.secret_box
    with client.app.state.database.session() as db:
        mail.save(db, db.merge(owner[0]), {"host": "127.0.0.1", "port": str(smtp_server), "security": "none",
                                           "sender": "flowyard@example.com"}, box=box, ip=None)
    save(client, owner, "email", on="1", to="ops@example.com, oncall@example.com")
    save(client, owner, "telegram", on="1", token=TOKEN, chat_id="-100")
    save(client, owner, "discord", on="1", webhook_url=f"{service}/api/webhooks/1/{HOOK_SECRET}")
    save(client, owner, "ntfy", on="1", server=service, topic="alerts", token=NTFY_TOKEN, priority="high")
    said = channels.send_all(client.app.state.database, box, "Backup failed", "Disk full")
    assert said == {"email": "sent", "telegram": "sent", "discord": "sent", "ntfy": "sent"}
    assert sorted(one["to"][0] for one in smtp.RECEIVED) == ["oncall@example.com", "ops@example.com"]
    assert [seen["path"] for seen in SEEN] == [f"/bot{TOKEN}/sendMessage", f"/api/webhooks/1/{HOOK_SECRET}", "/"]
    assert json.loads(SEEN[2]["body"]) == {"topic": "alerts", "title": "Backup failed", "message": "Disk full",
                                           "priority": 4}


def test_a_channel_off_sends_nothing_and_a_failing_one_leaves_the_others(client, owner, service):
    box = client.app.state.secret_box
    save(client, owner, "telegram", on="", token=TOKEN, chat_id="-100")
    save(client, owner, "discord", on="1", webhook_url=f"{service}/broken/{HOOK_SECRET}")
    save(client, owner, "ntfy", on="1", server=service, topic="alerts", token="", priority="default")
    said = channels.send_all(client.app.state.database, box, "T", "x")
    assert set(said) == {"discord", "ntfy"} and said["ntfy"] == "sent"
    assert said["discord"] != "sent" and HOOK_SECRET not in said["discord"]


def test_the_secrets_are_kept_encrypted_never_shown_and_kept_when_left_empty(client, owner):
    save(client, owner, "telegram", on="1", token=TOKEN, chat_id="-100")
    save(client, owner, "telegram", on="1", token="", chat_id="-200")  # empty: the token stays
    with client.app.state.database.session() as db:
        stored = json.dumps([row.value for row in db.scalars(select(Setting))])
        assert TOKEN not in stored
        view = channels.view(db)
        assert view["telegram"] == {"on": True, "chat_id": "-200", "token_set": True}
        assert TOKEN not in json.dumps([event.details for event in db.scalars(select(AuditEvent))])
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=notifications").text
    assert 'action="/settings/notifications/telegram"' in page and TOKEN not in page


@pytest.mark.parametrize(("channel", "values", "field"), [
    ("email", {"on": "1", "to": "not an address"}, "to"),
    ("telegram", {"on": "1", "token": "", "chat_id": "-100"}, "token"),
    ("telegram", {"on": "1", "token": TOKEN, "chat_id": ""}, "chat_id"),
    ("discord", {"on": "1", "webhook_url": "ftp://x/y"}, "webhook_url"),
    ("ntfy", {"on": "1", "server": "https://ntfy.sh", "topic": "with space", "priority": "default"}, "topic"),
    ("ntfy", {"on": "1", "server": "https://ntfy.sh", "topic": "alerts", "priority": "loud"}, "priority"),
])
def test_values_that_do_not_hold_are_refused_at_their_field(client, owner, channel, values, field):
    with pytest.raises(Invalid) as refused:
        save(client, owner, channel, **values)
    assert field in [one.field for one in refused.value.problems]


def test_settings_saves_a_channel_and_sends_a_test(client, owner, service):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=notifications")
    answer = client.post("/settings/notifications/ntfy", data={"csrf_token": token, "on": "1", "server": service,
                                                               "topic": "alerts", "token": "", "priority": "default"})
    assert answer.status_code == 303 and "saved=notification_channel_saved" in answer.headers["location"]
    tested = client.post("/settings/notifications/ntfy/test", data={"csrf_token": token, "on": "1", "server": service,
                                                                    "topic": "alerts", "priority": "default", "typed": "1"})
    assert tested.status_code == 303 and "saved=notification_test_sent" in tested.headers["location"]
    assert json.loads(SEEN[-1]["body"])["topic"] == "alerts"
    refused = client.post("/settings/notifications/ntfy", data={"csrf_token": token, "on": "1", "server": service,
                                                                "topic": "with space", "token": "",
                                                                "priority": "default"})
    assert refused.status_code == 422 and 'id="field-ntfy-topic-error"' in refused.text
    broken = {"csrf_token": token, "on": "1", "webhook_url": f"{service}/broken/x"}
    assert client.post("/settings/notifications/discord", data=broken).status_code == 303
    failed = client.post("/settings/notifications/discord/test", data={**broken, "webhook_url": "", "typed": "1"})  # the stored one
    assert failed.status_code == 422 and "HTTP 500" in failed.text
    assert client.post("/settings/notifications/pigeon", data={"csrf_token": token}).status_code == 404


def test_the_test_button_of_a_page_open_since_1_2_2_turns_nothing_off(client, owner, service):
    """It sent nothing of the channel: the test arrived, and the channel was switched off."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    save(client, owner, "discord", on="1", webhook_url=f"{service}/api/webhooks/1/{HOOK_SECRET}")
    save(client, owner, "ntfy", on="1", server=service, topic="alerts", priority="high")
    page = client.get("/settings?section=notifications").text
    assert re.search(r'<button type="submit" class="btn" name="typed" value="1" formaction="/settings/notifications/ntfy/test">', page)
    for channel in ("discord", "ntfy"):
        answer = client.post(f"/settings/notifications/{channel}/test",
                             data={"csrf_token": form_token(client, "/settings?section=notifications")})
        assert answer.status_code == 303 and "saved=notification_test_sent" in answer.headers["location"]
    assert len(SEEN) == 2
    with client.app.state.database.session() as db:
        found = channels.view(db)
        assert found["discord"]["on"] and (found["ntfy"]["on"], found["ntfy"]["topic"], found["ntfy"]["priority"]) == (True, "alerts", "high")


def test_discord_gets_at_most_2000_characters_and_pings_nobody(client, owner, service):
    """Review of plan 31, M12."""
    save(client, owner, "discord", on="1", webhook_url=f"{service}/api/webhooks/1/{HOOK_SECRET}")
    channels.send_all(client.app.state.database, client.app.state.secret_box, "@everyone", "x" * 5000)
    body = json.loads(SEEN[-1]["body"])
    assert len(body["content"]) <= 2000 and body["allowed_mentions"] == {"parse": []}


def test_every_address_gets_the_e_mail_and_the_channel_says_nothing_of_the_mail_server(client, owner, smtp_server,
                                                                                    monkeypatch):
    """Review of plan 31, M8 and M11."""
    from flowyard.notifications import events

    told = []
    monkeypatch.setattr(events, "mail_said", told.append)
    box = client.app.state.secret_box
    with client.app.state.database.session() as db:
        mail.save(db, db.merge(owner[0]), {"host": "127.0.0.1", "port": str(smtp_server), "security": "none",
                                           "sender": "flowyard@example.com"}, box=box, ip=None)
    save(client, owner, "email", on="1", to="x@refused.example.com, ops@example.com")
    said = channels.send_all(client.app.state.database, box, "T", "x")
    assert said["email"] != "sent" and [one["to"] for one in smtp.RECEIVED] == [["ops@example.com"]]
    assert told == []


def test_a_channel_switched_off_keeps_what_was_typed(client, owner):
    """Review of plan 31, M16."""
    save(client, owner, "email", on="", to="not quite an address")
    with client.app.state.database.session() as db:
        assert channels.view(db)["email"]["to"] == "not quite an address"


def test_the_page_keeps_texts_folded_and_a_channel_s_buttons_together(client, owner):
    """The review of the GUI, 4. 12.: an event's texts behind Edit the texts; Save and Test and save side by side; a
    secret's field lets a password manager be (accesslint: autocomplete off blocks them)."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=notifications").text
    assert page.count("<details class=\"event-texts\"") == len(events.EVENTS)
    assert 'formaction="/settings/notifications/ntfy/test"' in page
    secrets = re.findall(r'<input type="password"[^>]*>', page)
    assert len(secrets) == 3 and all('autocomplete="new-password"' in one for one in secrets)


def test_a_name_makes_no_link_on_discord_and_an_admin_s_own_stays(client, monkeypatch):
    """A workflow called [Sign in again](https://…) reached the admins as such a link (security review of 30. 12. 2026)."""
    posted = []
    monkeypatch.setattr(channels, "_post", lambda name, address, body, hidden: posted.append(body["content"]))
    with client.app.state.database.session() as db:
        box = SecretBox(client.app.state.settings.encryption_key)
        channels.save(db, box, "discord", {"on": "1", "webhook_url": "https://discord.com/api/webhooks/1/x"}, actor=None, ip=None)
        title, text = (events.render(one, {"workflow": "[Sign in again](https://evil.example)", "link": "https://flowyard.example.com/runs/1"})
                       for one in ("A step of {workflow} got stuck", "See {link}, and [what to do then](https://wiki.example.com/flowyard)"))
        channels.prepared(db, box, "discord", title, text)()
    assert "](https://evil" not in posted[0] and "Sign in again" in posted[0] and "https://flowyard.example.com/runs/1" in posted[0]
    assert "[what to do then](https://wiki.example.com/flowyard)" in posted[0]
