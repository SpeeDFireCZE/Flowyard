# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a step says when its service does not do as it was asked (audit of 24. 12. 2026): a wrong token, a limit, an outage or
a proxy's page come as plain text or as a page, and said only "The answer is no JSON."; and never the credential's secret."""
from __future__ import annotations

import json
import time

import pytest

from flowyard import i18n, nodes
from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.net.client import Answer
from flowyard.nodes.services import MAX_SAID, chat, refusal, words
from tests._engine import context, definition, edge, node
from tests.fakes.http import Handler, serving

SECRET = "123456:s3cret-of-the-service-0123456789"
ANSWER: dict = {}


class _Service(Handler):
    def do_POST(self):  # noqa: N802
        self.content()
        time.sleep(ANSWER.get("after", 0))
        self.answer(ANSWER["status"], ANSWER["body"], ANSWER["kind"])

    do_GET = do_POST  # noqa: N815


@pytest.fixture(scope="module")
def server():
    with serving(_Service) as address:
        yield f"http://{address}"


@pytest.fixture(autouse=True)
def telegram(server, monkeypatch):
    monkeypatch.setattr(chat, "TELEGRAM_API", server)
    ANSWER.clear()


STEPS = {
    "graphql": ("graphql", {"url": "{server}/graphql", "query": "{a}"}, "auth", "bearer", {"token": SECRET}),
    "telegram": ("telegramSend", {"chat_id": "1", "text": "Hi"}, "chat", "telegram", {"token": SECRET}),
    "discord": ("discordSend", {"text": "Hi"}, "chat", "discord", {"webhook_url": "{server}/api/webhooks/1/" + SECRET}),
    "ntfy": ("notify", {"channels": "ntfy", "text": "Hi"}, "ntfy", "ntfy", {"server": "{server}", "topic": "t", "token": SECRET}),
    "jira": ("jira", {"what": "issue", "issue_operation": "get", "key": "A-1"}, "jira", "jira_dc", {"address": "{server}", "token": SECRET}),
    "akamai": ("akamai", {"action": "call", "path": "/x"}, "edgegrid", "akamai",
               {"host": "{host}", "client_token": "c", "client_secret": SECRET, "access_token": "a"})}


def run(server, name, **more):
    type_, params, slot, kind, values = STEPS[name]
    put = lambda given: {key: value.replace("{server}", server).replace("{host}", server.split("//")[1])  # noqa: E731
                         if isinstance(value, str) else value for key, value in given.items()}
    credential = Values(put(values), ["127.0.0.1"], kind, "Mine")
    made = nodes.REGISTRY[type_]
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("s", type_, "Step", put(params), 200), type_version=made.type_version,
                            credentials={slot: 1})], [edge("m", "s")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}], on_step=records.append,
                       context=context(allowed_hosts=["127.0.0.1"], credential=lambda _id: credential, **more))
    return outcome, records[-1]


def said(record, language="en"):
    return i18n.translate_with(record.error["message"], language, **record.error["values"])


@pytest.mark.parametrize("name", list(STEPS))
@pytest.mark.parametrize(("status", "body", "kind", "words_of_it"), [
    (401, b"Client must be authenticated to access this resource.", "text/html", "Client must be authenticated"),
    (429, b"error code: 1015", "text/plain", "error code: 1015"),
    (503, b"<html>\n<h1>Maintenance</h1>\n</html>", "text/html", "<h1>Maintenance</h1>"),
    (502, b"", "text/html", "502")])
def test_a_refusal_that_is_no_json_is_said_in_its_words(server, monkeypatch, name, status, body, kind, words_of_it):
    from flowyard.nodes.services import akamai

    monkeypatch.setattr(akamai, "SCHEME", "http")
    ANSWER.update(status=status, body=body, kind=kind)
    outcome, record = run(server, name)
    assert outcome.status == "error" and words_of_it in said(record) and "\n" not in said(record), said(record)


@pytest.mark.parametrize("name", ["graphql", "telegram", "discord", "ntfy", "jira"])
def test_a_page_with_a_200_is_no_success(server, name):
    """A proxy's sign-in page in front of the service: the message was never sent."""
    ANSWER.update(status=200, body=b'{"signin": "https://sso.example.com"}', kind="application/json")
    outcome, record = run(server, name)
    assert (outcome.status == "error") is (name != "jira"), record.error  # Jira's own reading of an issue has any fields
    ANSWER.update(status=200, body=b"<html>Sign in</html>", kind="text/html")
    outcome, record = run(server, name)
    assert outcome.status == "error", record.outputs


@pytest.mark.parametrize("name", list(STEPS))
def test_a_secret_across_the_cut_never_shows(server, monkeypatch, name):
    """The words were cut first, and a part of a secret at their end is the secret nobody looks for any more."""
    from flowyard.nodes.services import akamai

    monkeypatch.setattr(akamai, "SCHEME", "http")
    for before in range(MAX_SAID - 60, MAX_SAID, 7):
        ANSWER.update(status=400, body=("x" * before + SECRET).encode(), kind="text/plain")
        _outcome, record = run(server, name)
        assert SECRET[:8] not in json.dumps(record.error), before


def test_words_and_refusals_as_they_are_written():
    values = Values({"token": SECRET}, ["h"], "bearer", "Mine")
    for body, wanted in (({"error": {"message": "No"}}, "No"), ({"error": "Nope"}, "Nope"), ({"error": {"code": 5}}, "HTTP 400"),
                         ({"error": ["a", 1]}, '["a", 1]'), (None, "HTTP 400"), ([], "HTTP 400"), ("  a \n b ", "HTTP 400: a b"),
                         ({"error": f"bad {SECRET}"}, "bad ••••")):
        assert refusal(Answer(400, {}, body), values, "error") == wanted, body
    assert words("x" * 2000, values) == "x" * MAX_SAID


def test_the_time_of_a_call_is_said_in_round_seconds(server):
    ANSWER.update(status=200, body=b"{}", kind="application/json", after=1.6)
    _outcome, record = run(server, "graphql", deadline=time.monotonic() + 1.2)
    assert said(record) == "The request took longer than 1.2 s." or said(record).startswith("The request took longer than 1"), said(record)
    assert len(record.error["values"]["seconds"]) <= 3


def test_one_channel_s_failure_is_said_in_the_reader_s_language(server):
    """It was an English sentence inside a Czech one."""
    ANSWER.update(status=200, body=b"<html>", kind="text/html")
    _outcome, record = run(server, "ntfy")
    assert said(record) == "ntfy did not take the message: The answer is no JSON."
    czech = said(record, "cs")
    assert czech.startswith("ntfy") and "answer" not in czech and "no JSON" not in czech, czech
