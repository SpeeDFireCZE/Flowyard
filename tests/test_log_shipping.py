# SPDX-License-Identifier: AGPL-3.0-or-later
"""The log sent on (plan 42; spec 2026-12-05 log shipping): OpenSearch or Elasticsearch's _bulk and Logstash's http
input; masked as the log page masks; a full queue or a target that fails leaves lines out, counted, never blocking."""
from __future__ import annotations

import json
import logging

import pytest

from flowyard import instance_settings, logship
from flowyard.models import AuditEvent
from flowyard.net.client import Answer, RequestFailed
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login


class Target:
    def __init__(self, answers=None):
        self.calls, self.answers = [], list(answers or [])

    def __call__(self, method, url, **given):
        self.calls.append({"method": method, "url": url, "body": given["content"].read(),
                           "headers": dict(given["headers"]), "allowed": given["allowed"]})
        answer = self.answers.pop(0) if self.answers else Answer(200, {}, '{"errors":false}')
        if isinstance(answer, Exception):
            raise answer
        return answer


def shipper(client, target, **chosen):
    with client.app.state.database.session() as db:
        logship.save(db, client.app.state.secret_box, {"on": "1", "url": "http://logs.internal:9200",
                                                        **chosen}, actor=None, ip=None)
    made = logship.Shipper(client.app.state.database, client.app.state.settings, client.app.state.secret_box,
                           send=target)
    made.configure()
    made._stop.set()  # the test sends by hand
    return made


def record(message, level=logging.INFO, name="flowyard.runs"):
    return logging.LogRecord(name, level, __file__, 1, message, None, None)


def test_bulk_goes_to_one_index_line_by_line(client):
    target = Target()
    made = shipper(client, target, kind="bulk", index="flowyard-logs")
    try:
        made.handler.emit(record("first"))
        made.handler.emit(record("second ž", logging.WARNING))
        made.flush()
    finally:
        made.stop()
    (call,) = target.calls
    assert call["url"] == "http://logs.internal:9200/_bulk" and call["allowed"] == ["logs.internal"]
    assert call["headers"]["Content-Type"] == "application/x-ndjson"
    lines = [json.loads(line) for line in call["body"].decode().splitlines()]
    assert lines[0] == {"index": {"_index": "flowyard-logs"}} and lines[2] == lines[0]
    assert [lines[1]["message"], lines[3]["message"]] == ["first", "second ž"]
    assert lines[3]["level"] == "WARNING" and lines[1]["service"] == "flowyard" and "@timestamp" in lines[1]
    assert made.status()["sent"] == 2


def test_logstash_gets_a_json_array_with_basic_or_an_api_key(client):
    target = Target()
    made = shipper(client, target, kind="json", auth="basic", user="shipper", secret="pa55word")
    try:
        made.handler.emit(record("one"))
        made.flush()
    finally:
        made.stop()
    (call,) = target.calls
    assert call["url"] == "http://logs.internal:9200" and json.loads(call["body"])[0]["message"] == "one"
    assert call["headers"]["Authorization"].startswith("Basic ")
    keyed = shipper(client, Target(), kind="bulk", auth="apikey", secret="abc123key")
    try:
        assert logship.headers(keyed.chosen, keyed.secret) == [("Authorization", "ApiKey abc123key")]
    finally:
        keyed.stop()


def test_secrets_are_masked_before_they_go(client):
    target = Target()
    made = shipper(client, target)
    try:
        made.handler.emit(record(f"key {client.app.state.settings.secret_key} and password=hunter22"))
        made.flush()
    finally:
        made.stop()
    sent = target.calls[0]["body"].decode()
    assert client.app.state.settings.secret_key not in sent and "hunter22" not in sent


def test_the_own_lines_and_lower_levels_stay_out(client):
    made = shipper(client, Target(), level="WARNING")
    try:
        made.handler.emit(record("info"))
        made.handler.emit(record("about itself", logging.ERROR, "flowyard.logship"))
        made.handler.emit(record("httpx says", logging.ERROR, "httpx"))
        made.handler.emit(record("kept", logging.ERROR))
        assert [one["message"] for one in made.take()] == ["kept"]
    finally:
        made.stop()


def test_a_full_queue_and_a_failing_target_leave_lines_out_counted(client, monkeypatch):
    monkeypatch.setattr(logship, "MAX_QUEUE", 2)
    target = Target([RequestFailed("failed")] * 3)
    made = shipper(client, target)
    try:
        for number in range(3):
            made.handler.emit(record(f"line {number}"))
        assert made.dropped == 1
        made._stop.clear()
        monkeypatch.setattr(made._stop, "wait", lambda _seconds: False)
        made.flush()
    finally:
        made.stop()
    assert len(target.calls) == logship.RETRIES and made.dropped == 3 and made.last_error == "failed"


def test_errors_in_a_bulk_answer_count_as_a_failure(client):
    made = shipper(client, Target([Answer(200, {}, '{"took":1,"errors":true,"items":[]}')]))
    try:
        assert made.ship([logship.document(record("x"), "h")]) is False
    finally:
        made.stop()


@pytest.mark.parametrize(("values", "field"), [({"url": "ftp://x"}, "url"), ({"url": ""}, "url"),
                                               ({"index": "Big Index"}, "index"),
                                               ({"auth": "basic", "user": ""}, "user"),
                                               ({"auth": "apikey"}, "secret")])
def test_the_form_is_checked(client, values, field):
    with client.app.state.database.session() as db, pytest.raises(logship.Invalid) as refused:
        logship.save(db, client.app.state.secret_box, {"on": "1", "url": "https://logs.example", **values},
                     actor=None, ip=None)
    assert field in refused.value.problems


def test_settings_save_it_and_keep_the_secret_encrypted(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=log").text
    assert 'action="/settings/log/shipping"' in page
    answer = client.post("/settings/log/shipping", data={
        "csrf_token": form_token(client, "/settings?section=log"), "on": "1", "url": "https://logs.example:9200",
        "kind": "bulk", "index": "flowyard", "auth": "apikey", "user": "", "secret": "s3cret-api-key",
        "level": "WARNING"})
    assert answer.status_code == 303
    with client.app.state.database.session() as db:
        chosen = logship.load(db)
        assert chosen.on and chosen.level == "WARNING" and chosen.auth == "apikey"
        from flowyard.models.settings import Setting

        stored = db.get(Setting, logship.SECRET_KEY)
        assert stored.is_secret and "s3cret-api-key" not in stored.value
        assert instance_settings.get_secret(db, logship.SECRET_KEY, client.app.state.secret_box) == "s3cret-api-key"
        assert all("s3cret-api-key" not in json.dumps(event.details) for event in db.query(AuditEvent))
    assert "s3cret-api-key" not in client.get("/settings?section=log").text
    client.app.state.logship.stop()
