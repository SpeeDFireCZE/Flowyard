# SPDX-License-Identifier: AGPL-3.0-or-later
"""Telegram and Discord: send a message (the owner, 3. 12.). The bot's token and the channel's webhook address are
credentials (secret values); a message for each item; the service's answer goes on; a refusal in the service's words,
never with the token; only the services' own hosts are called."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flowyard.credentials import runtime
from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.nodes.services import chat
from tests._engine import context, definition, edge, node

TOKEN = "123456:ABC-secret_token_0123456789abcdefgh"
SEEN: list[dict] = []


class _Service(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - the name http.server calls
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        SEEN.append({"path": self.path, "body": body})
        if "refuse" in self.path or body.get("chat_id") == "nobody":
            status, answer = 400, {"ok": False, "description": "Bad Request: chat not found"}
        elif "/bot" in self.path:
            status, answer = 200, {"ok": True, "result": {"message_id": 41, "chat": {"id": body.get("chat_id")}}}
        else:
            status, answer = 200, {"id": "9001", "channel_id": "77"}
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        return


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Service)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def run(step, params, kind, values, items=({"json": {"name": "Ada"}},)):
    SEEN.clear()
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("c", step, "Chat", params, 200), credentials={"chat": 5})], [edge("m", "c")])
    records = []
    given = Values(values, ["127.0.0.1"], kind, "Chat", "uat")
    outcome = walk.run(flow, start_node_id="m", first_items=list(items),
                       context=context(allowed_hosts=["127.0.0.1"], credential=lambda chosen: given),
                       on_step=records.append)
    return outcome, records[-1]


def test_telegram_sends_each_item_s_text_to_the_chat(server, monkeypatch):
    monkeypatch.setattr(chat, "TELEGRAM_API", server)
    outcome, record = run("telegramSend", {"chat_id": "-100200", "text": "Hello {{ json.name }}",
                                           "silent": True}, "telegram", {"token": TOKEN},
                          items=({"json": {"name": "Ada"}}, {"json": {"name": "Bob"}}))
    assert outcome.status == "success"
    assert [(seen["path"], seen["body"]) for seen in SEEN] == [
        (f"/bot{TOKEN}/sendMessage", {"chat_id": "-100200", "text": "Hello Ada", "disable_notification": True}),
        (f"/bot{TOKEN}/sendMessage", {"chat_id": "-100200", "text": "Hello Bob", "disable_notification": True})]
    assert record.outputs["main"][0]["json"]["telegram"] == {"message_id": 41, "chat_id": "-100200"}


def test_telegram_formatting_is_sent_as_chosen(server, monkeypatch):
    monkeypatch.setattr(chat, "TELEGRAM_API", server)
    run("telegramSend", {"chat_id": "1", "text": "*bold*", "format": "markdown"}, "telegram", {"token": TOKEN})
    assert SEEN[0]["body"] == {"chat_id": "1", "text": "*bold*", "parse_mode": "MarkdownV2"}


def test_a_refusal_says_the_service_s_words_never_the_token(server, monkeypatch):
    monkeypatch.setattr(chat, "TELEGRAM_API", server)
    outcome, record = run("telegramSend", {"chat_id": "nobody", "text": "x"}, "telegram", {"token": TOKEN})
    assert outcome.status == "error"
    said = json.dumps([record.error, outcome.error_values if hasattr(outcome, "error_values") else None])
    assert "chat not found" in said and TOKEN not in said and "ABC-secret" not in said


def test_discord_posts_the_content_and_the_name(server):
    outcome, record = run("discordSend", {"text": "Run {{ json.name }} done", "username": "Flowyard"}, "discord",
                          {"webhook_url": f"{server}/api/webhooks/77/secret-part"})
    assert outcome.status == "success"
    assert SEEN == [{"path": "/api/webhooks/77/secret-part?wait=true",
                     "body": {"content": "Run Ada done", "username": "Flowyard"}}]
    assert record.outputs["main"][0]["json"]["discord"] == {"message_id": "9001"}


def test_an_empty_text_is_refused_before_anything_is_sent(server, monkeypatch):
    monkeypatch.setattr(chat, "TELEGRAM_API", server)
    outcome, record = run("telegramSend", {"chat_id": "1", "text": "  "}, "telegram", {"token": TOKEN})
    assert outcome.status == "error" and SEEN == [] and record.error["message"] == "Fill in the text."


def test_the_services_hosts_are_fixed_and_their_values_are_secrets():
    assert runtime.FIXED_HOSTS == {"telegram": ["api.telegram.org"], "discord": ["discord.com", "discordapp.com"],
                                   "discord_bot": ["discord.com", "discordapp.com"],  # plan 36: a bot reads a channel
                                   # the step AI (plan 32): a provider's key to the provider only
                                   "anthropic": ["api.anthropic.com"], "openai": ["api.openai.com"],
                                   "gemini": ["generativelanguage.googleapis.com"]}
    assert "webhook_url" in runtime.SECRET_FIELDS


@pytest.mark.parametrize(("kind", "values", "field", "ok"), [
    ("telegram", {"token": TOKEN}, None, True),
    ("telegram", {"token": "not a token"}, "production.token", False),
    ("discord", {"webhook_url": "https://discord.com/api/webhooks/1/abc"}, None, True),
    ("discord", {"webhook_url": "https://evil.example/api/webhooks/1/abc"}, "production.webhook_url", False),
])
def test_a_credential_of_a_chat_checks_its_value(database, kind, values, field, ok):
    from flowyard.credentials import service
    from flowyard.projects import Invalid
    from tests._world import build
    from tests.test_credentials import BOX

    people, ids = build(database)
    with database.session() as db:
        if ok:
            service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Chat", type=kind, production=values)
            return
        with pytest.raises(Invalid) as refused:
            service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Chat", type=kind, production=values)
        assert [problem.field for problem in refused.value.problems] == [field]


def test_a_chat_value_copied_with_a_stray_space_or_line_is_taken(database):
    """Review of 3. 12., 11."""
    from flowyard.credentials import service, store
    from tests._world import build
    from tests.test_credentials import BOX

    people, ids = build(database)
    with database.session() as db:
        made = service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Bot", type="telegram",
                              production={"token": f" {TOKEN}\n"})
        assert store.get(BOX, made, "production")["token"] == TOKEN
