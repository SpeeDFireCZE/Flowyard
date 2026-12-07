# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 30, Task 2 (the owner, 3. 12.): the step Notify sends one message each time it runs, to the channels ticked:
e-mail, Telegram, Discord and ntfy, each through a credential of its own (the owner, 3. 12.: never the instance's
mail server, which is the instance's own, for invitations and passwords). A
channel that fails leaves the others; the step fails naming it unless told to go on; never a secret in what it
says."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.nodes.services import chat
from tests._engine import context, definition, edge, node
from tests.fakes import smtp

TOKEN = "123456:ABC-secret_token_0123456789abcdefgh"
NTFY_TOKEN = "tk_secret_ntfy_token_1234567890"
SEEN: list[dict] = []


class _Service(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        SEEN.append({"path": self.path, "body": raw.decode(), "headers": {k.lower(): v for k, v in self.headers.items()}})
        status = 500 if "broken" in self.path else 200
        data = json.dumps({"ok": status == 200, "result": {"message_id": 7}, "id": "9", "description": "down"}).encode()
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


def run(params, credentials, values, *, items=({"json": {"name": "Ada"}}, {"json": {"name": "Bob"}})):
    SEEN.clear()
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("n", "notify", "Notify", params, 200), credentials=credentials)], [edge("m", "n")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=list(items),
                       context=context(allowed_hosts=["127.0.0.1"], credential=lambda chosen: values[chosen]),
                       on_step=records.append)
    return outcome, records[-1]


def test_one_message_a_run_to_each_channel_ticked(server, monkeypatch):
    monkeypatch.setattr(chat, "TELEGRAM_API", server)
    values = {1: Values({"token": TOKEN}, ["127.0.0.1"], "telegram", "Bot", "uat"),
              2: Values({"webhook_url": f"{server}/api/webhooks/1/x"}, ["127.0.0.1"], "discord", "Hook", "uat"),
              3: Values({"server": server, "topic": "alerts", "token": NTFY_TOKEN}, ["127.0.0.1"], "ntfy", "Phone", "uat")}
    outcome, record = run({"channels": "telegram, discord, ntfy", "title": "Failed: {{ json.name }}",
                           "text": "Order of {{ json.name }}", "chat_id": "-100", "priority": "high"},
                          {"telegram": 1, "discord": 2, "ntfy": 3}, values)
    assert outcome.status == "success"
    paths = [seen["path"] for seen in SEEN]
    assert paths == [f"/bot{TOKEN}/sendMessage", "/api/webhooks/1/x?wait=true", "/"]
    ntfy = SEEN[2]  # JSON to the server: a title in any language (a header would not carry it)
    assert json.loads(ntfy["body"]) == {"topic": "alerts", "title": "Failed: Ada", "message": "Order of Ada",
                                        "priority": 4}
    assert ntfy["headers"]["authorization"] == f"Bearer {NTFY_TOKEN}"
    out = record.outputs["main"]
    assert [item["json"]["name"] for item in out] == ["Ada", "Bob"]  # the items go on
    assert out[0]["json"]["notify"] == {"telegram": "sent", "discord": "sent", "ntfy": "sent"}


def test_email_through_its_smtp_credential(server):
    smtp.RECEIVED.clear()
    running, port = smtp.start()
    try:
        values = {4: Values({"host": "127.0.0.1", "port": str(port), "security": "none", "from": "fy@example.com"},
                            ["127.0.0.1"], "smtp", "Mail", "uat")}
        outcome, _record = run({"channels": "email", "title": "Failed: {{ json.name }}", "text": "Order of {{ json.name }}",
                                "email_to": "ops@example.com"}, {"smtp": 4}, values)
    finally:
        running.shutdown()
        running.server_close()
    assert outcome.status == "success" and len(smtp.RECEIVED) == 1  # one message, the first item's data
    assert smtp.RECEIVED[0]["to"] == ["ops@example.com"] and "Failed: Ada" in smtp.RECEIVED[0]["data"]


def test_email_without_its_smtp_credential_fails_and_never_takes_the_instance_s(server):
    """The owner, 3. 12.: the mail server of Settings → Email is the instance's own (invitations, passwords)."""
    outcome, record = run({"channels": "email", "title": "T", "text": "Body", "email_to": "ops@example.com"}, {}, {})
    assert outcome.status == "error" and "E-mail" in json.dumps(record.error)
    assert "Choose an e-mail account." in json.dumps(record.error)


def test_a_channel_that_fails_leaves_the_others_and_never_says_a_secret(server, monkeypatch):
    monkeypatch.setattr(chat, "TELEGRAM_API", server + "/broken")
    values = {1: Values({"token": TOKEN}, ["127.0.0.1"], "telegram", "Bot", "uat"),
              3: Values({"server": server, "topic": "alerts", "token": NTFY_TOKEN}, ["127.0.0.1"], "ntfy", "Phone", "uat")}
    params = {"channels": "telegram, ntfy", "title": "T", "text": "x", "chat_id": "-100"}
    outcome, record = run(params, {"telegram": 1, "ntfy": 3}, values)
    said = json.dumps([record.error, getattr(outcome, "error_values", None)])
    assert outcome.status == "error" and "Telegram" in said and TOKEN not in said and NTFY_TOKEN not in said
    assert json.loads(SEEN[-1]["body"])["topic"] == "alerts"  # ntfy still went
    outcome, record = run({**params, "go_on": True}, {"telegram": 1, "ntfy": 3}, values)
    assert outcome.status == "success" and record.outputs["main"][0]["json"]["notify"]["ntfy"] == "sent"
    assert record.outputs["main"][0]["json"]["notify"]["telegram"].startswith("failed")


def test_no_channel_or_no_text_is_refused_in_words():
    outcome, record = run({"channels": "", "title": "T", "text": "x"}, {}, {})
    assert outcome.status == "error" and record.error["message"] == "Tick a channel."
    outcome, record = run({"channels": "email", "title": "", "text": "  ", "email_to": "a@example.com"}, {}, {})
    assert outcome.status == "error" and record.error["message"] == "Fill in the text."


@pytest.mark.parametrize(("values", "field"), [
    ({"topic": "alerts"}, None), ({"server": "https://ntfy.example.com", "topic": "alerts", "token": "tk_x"}, None),
    ({"topic": "with space"}, "production.topic"), ({"server": "ftp://x", "topic": "alerts"}, "production.server"),
])
def test_an_ntfy_credential_checks_its_values(database, values, field):
    from flowyard.credentials import service
    from flowyard.projects import Invalid
    from tests._world import build
    from tests.test_credentials import BOX

    people, ids = build(database)
    with database.session() as db:
        if field is None:
            service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Phone", type="ntfy", production=values)
            return
        with pytest.raises(Invalid) as refused:
            service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Phone", type="ntfy", production=values)
        assert [problem.field for problem in refused.value.problems] == [field]


def test_a_retry_sends_again_only_where_it_failed(server, monkeypatch):
    """Review I3: one message each execution, also when Retry tries again after a channel failed."""
    monkeypatch.setattr(chat, "TELEGRAM_API", server + "/broken")
    SEEN.clear()
    values = {1: Values({"token": TOKEN}, ["127.0.0.1"], "telegram", "Bot", "uat"),
              3: Values({"server": server, "topic": "alerts"}, ["127.0.0.1"], "ntfy", "Phone", "uat")}
    step = dict(node("n", "notify", "Notify", {"channels": "telegram, ntfy", "title": "T", "text": "x",
                                                "chat_id": "-100"}, 200),
                credentials={"telegram": 1, "ntfy": 3}, settings={"retry": {"max": 2, "wait_seconds": 1}})
    flow = definition([node("m", "manualTrigger", "Start"), step], [edge("m", "n")])
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}],
                       context=context(allowed_hosts=["127.0.0.1"], credential=lambda chosen: values[chosen]),
                       on_step=lambda record: None)
    assert outcome.status == "error"
    assert [seen["path"] for seen in SEEN].count("/") == 1  # ntfy once, Telegram three times
    assert sum(1 for seen in SEEN if "sendMessage" in seen["path"]) == 3


def test_email_says_the_addresses_refused_and_a_missing_sender(server):
    """Review M5."""
    smtp.RECEIVED.clear()
    running, port = smtp.start()
    try:
        base = {"host": "127.0.0.1", "port": str(port), "security": "none"}
        values = {4: Values({**base, "from": "fy@example.com"}, ["127.0.0.1"], "smtp", "Mail", "uat"),
                  5: Values(dict(base), ["127.0.0.1"], "smtp", "No sender", "uat")}
        params = {"channels": "email", "title": "T", "text": "Body", "email_to": "ops@example.com, x@refused.example.com"}
        outcome, record = run(params, {"smtp": 4}, values)
        assert outcome.status == "success"
        assert record.outputs["main"][0]["json"]["notify"]["email"] == "sent; refused: x@refused.example.com"
        outcome, record = run(params, {"smtp": 5}, values)
        assert outcome.status == "error" and "no email address" in json.dumps(record.error)
    finally:
        running.shutdown()
        running.server_close()
