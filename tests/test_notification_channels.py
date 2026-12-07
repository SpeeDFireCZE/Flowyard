# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 31, Task 3 (spec 2026-12-04 tasks and notifications, §3): the instance's notifications go through the channels
an admin sets in Settings → Notifications: e-mail (through Settings → Email), Telegram, Discord and ntfy; each on or
off, with Send a test; their secrets encrypted and never shown again."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import select

from flowyard import mail
from flowyard.models import AuditEvent, Setting
from flowyard.nodes.services import chat
from flowyard.notifications import channels
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login
from tests.fakes import smtp

TOKEN = "123456:ABC-secret_token_0123456789abcdefgh"
HOOK_SECRET = "hook-secret-part-0123456789"
NTFY_TOKEN = "tk_secret_ntfy_token_1234567890"
SEEN: list[dict] = []


class _Service(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        SEEN.append({"path": self.path, "body": raw.decode(), "headers": {k.lower(): v for k, v in self.headers.items()}})
        status = 500 if "broken" in self.path else 200
        data = json.dumps({"ok": status == 200, "result": {}, "id": "1", "description": "down"}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        return


@pytest.fixture
def service(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Service)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{httpd.server_address[1]}"
    monkeypatch.setattr(chat, "TELEGRAM_API", address)
    SEEN.clear()
    yield address
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def smtp_server():
    smtp.RECEIVED.clear()
    found, port = smtp.start()
    yield port
    found.shutdown()
    found.server_close()


def admin_of(client, owner):
    with client.app.state.database.session() as db:
        return db.merge(owner[0])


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
    with pytest.raises(channels.ChannelsInvalid) as refused:
        save(client, owner, channel, **values)
    assert field in refused.value.problems


def test_settings_saves_a_channel_and_sends_a_test(client, owner, service):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=notifications")
    answer = client.post("/settings/notifications/ntfy", data={"csrf_token": token, "on": "1", "server": service,
                                                               "topic": "alerts", "token": "", "priority": "default"})
    assert answer.status_code == 303 and "saved=notification_channel_saved" in answer.headers["location"]
    tested = client.post("/settings/notifications/ntfy/test", data={"csrf_token": token})
    assert tested.status_code == 303 and "saved=notification_test_sent" in tested.headers["location"]
    assert json.loads(SEEN[-1]["body"])["topic"] == "alerts"
    refused = client.post("/settings/notifications/ntfy", data={"csrf_token": token, "on": "1", "server": service,
                                                                "topic": "with space", "token": "",
                                                                "priority": "default"})
    assert refused.status_code == 422 and 'id="field-ntfy-topic-error"' in refused.text
    broken = client.post("/settings/notifications/discord", data={"csrf_token": token, "on": "1",
                                                                  "webhook_url": f"{service}/broken/x"})
    assert broken.status_code == 303
    failed = client.post("/settings/notifications/discord/test", data={"csrf_token": token})
    assert failed.status_code == 422 and "HTTP 500" in failed.text
    assert client.post("/settings/notifications/pigeon", data={"csrf_token": token}).status_code == 404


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
    """The review of the GUI, 4. 12.: an event's texts behind Edit the texts; Save and Send a test side by side; a
    secret's field lets a password manager be (accesslint: autocomplete off blocks them)."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=notifications").text
    assert page.count("<details class=\"event-texts\"") == 7  # disk and database: plan 55
    assert 'form="notification-test-ntfy"' in page and 'id="notification-test-ntfy"' in page
    import re

    secrets = re.findall(r'<input type="password"[^>]*>', page)
    assert len(secrets) == 3 and all('autocomplete="new-password"' in one for one in secrets)
