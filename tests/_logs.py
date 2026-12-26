# SPDX-License-Identifier: AGPL-3.0-or-later
"""For the tests of the logs sent on: a target that keeps what it was sent, what people are told, and a feed without its
thread."""
from __future__ import annotations

import json
import logging

from flowyard import logship
from flowyard.net.client import Answer
from flowyard.notifications import channels

ADDRESS = "http://logs.internal:9200"


class Target:
    """In place of net.client.send: the answers in turn (an exception is raised), then 200."""

    def __init__(self, answers=None):
        self.calls, self.answers = [], list(answers or [])

    def __call__(self, method, url, **given):
        self.calls.append({"method": method, "url": url, "body": given["content"].read(),
                           "headers": dict(given["headers"]), "allowed": given["allowed"], "follow": given["follow"]})
        answer = self.answers.pop(0) if self.answers else Answer(200, {}, '{"errors":false}')
        if isinstance(answer, Exception):
            raise answer
        return answer

    def documents(self, call=-1):
        """The lines of a call, whichever way they were written."""
        text = self.calls[call]["body"].decode()
        return json.loads(text) if text.startswith("[") else [json.loads(line) for line in text.splitlines()[1::2]]

    def sent(self, since=0):
        """The lines of every call from the call `since` on."""
        return [one for call in range(since, len(self.calls)) for one in self.documents(call)]


def choose(client, name, **chosen):
    app = client.app.state
    with app.database.session() as db:
        logship.save(db, app.secret_box, name, {"on": "1", "url": ADDRESS, **chosen}, actor=None, ip=None)


def saved(client, logs, name, **chosen):
    """As a save in Settings: it is kept, and the log goes so."""
    app = client.app.state
    with app.database.session() as db:
        logship.save(db, app.secret_box, name, {"on": "1", "url": ADDRESS, **chosen}, actor=None, ip=None)
        logs.keep(db, name)


def feeds_of(client, send=None):
    """The logs of a server of the instance."""
    app = client.app.state
    return logship.Feeds(app.database, app.settings, app.secret_box, send=send or Target())


def feed(client, name="app", send=None, **chosen):
    """The log as it is chosen, for a test that looks by hand (no thread)."""
    choose(client, name, **chosen)
    return kept(client, name, send)


def kept(client, name, send=None):
    """The same as the setting is already."""
    app = client.app.state
    with app.database.session() as db:
        setting, secret = logship.load(db, name), logship.kept_secret(db, app.secret_box, name)
    made = feeds_of(client, send)._made(name, setting, secret)
    made._thread.start = lambda: None
    return made


def told_to_people(client, monkeypatch):
    """Telegram, Discord and ntfy set in Settings → Notifications, and what each is sent: (address, body)."""
    told, app = [], client.app.state

    def send(_method, url, **given):
        told.append((url, given["json_body"]))
        return Answer(200, {}, {})

    monkeypatch.setattr(channels.http, "send", send)
    with app.database.session() as db:
        for channel, values in (("telegram", {"token": "123:abc", "chat_id": "7"}), ("ntfy", {"topic": "alerts"}),
                                ("discord", {"webhook_url": "https://discord.example/hook"})):
            channels.save(db, app.secret_box, channel, {"on": "", **values}, actor=None, ip=None, check=True)
    return told


def record(message, level=logging.INFO, name="flowyard.runs"):
    return logging.LogRecord(name, level, __file__, 1, message, None, None)
