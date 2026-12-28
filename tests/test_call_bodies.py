# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a call from outside may carry and what of it reaches the run (audit of 24. 12. 2026): data a run and both
databases can keep, or a refusal in the webhook's own look with one line in the log - never an unhandled error."""
from __future__ import annotations

import logging
import time

import pytest
from starlette.testclient import TestClient

from flowyard.engine import StepFailed
from flowyard.web import webhooks
from tests._speed import slower
from tests._world import build
from tests.test_webhook_auth import _signed, credential, hooked
from tests.test_webhook_misses import lines
from tests.test_webhooks import deploy, flow, runs

FORM = "application/x-www-form-urlencoded"
JSON = {"Content-Type": "application/json"}


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    deploy(client, people, ids)
    return client, people, ids


def _call(client, body, kind, path="/webhook/orders/new"):
    """The answer as a real server gives it (an error nobody caught is a 500, not the test's)."""
    return TestClient(client.app, raise_server_exceptions=False).post(path, content=body, headers={"Content-Type": kind})


def _item(client):
    return runs(client)[-1].start_items[0]


def _nested(levels):
    return b"[" * levels + b"]" * levels


def test_a_body_nested_deeper_than_a_run_takes_is_refused_in_one_line(world, caplog):
    """10 KB of brackets were a 500 with a megabyte of traceback in the log."""
    client, *_ = world
    assert _call(client, _nested(60), "application/json").status_code == 202
    for levels in (70, 600, 5000):
        caplog.clear()
        answer = _call(client, _nested(levels), "application/json")
        assert (answer.status_code, answer.json()) == (400, {"error": "the body nests too deeply"}), levels
        assert sum(len(record.getMessage()) + len(record.exc_text or "") for record in caplog.records) < 1000
    assert len(runs(client)) == 1


def test_a_number_beyond_any_number_is_no_json(world):
    """1e999 became Infinity, which PostgreSQL refuses to store."""
    client, *_ = world
    answer = _call(client, b'{"n": 1e999}', "application/json")
    assert (answer.status_code, answer.json()) == (400, {"error": "the body is no JSON"})
    assert _call(client, b'{"n": 1e300}', "application/json").status_code == 202


@pytest.mark.database
def test_half_of_an_emoji_does_not_break_the_run(world, make_client):
    """A text cut in the middle of an emoji (JavaScript's slice) holds half of it, which no UTF-8 can write."""
    client, people, ids = world
    deploy(client, people, ids, flow("after_last"))
    with_workers = make_client(workers=1)
    answer = with_workers.post("/webhook/orders/new", content=b'{"n": "cut \\ud83d", "\\ud83dk": 1}', headers=JSON)
    assert answer.status_code == 200 and answer.json()["seen"] == "cut �"
    assert _item(client)["json"]["body"] == {"n": "cut �", "�k": 1}


def test_a_urlencoded_body_goes_by_the_cap_of_every_body(world, caplog):
    """A field over 1 MB got the application's HTML page with 400 and no line in the log."""
    client, *_ = world
    caplog.set_level(logging.INFO)
    assert _call(client, b"payload=" + b"x" * (3 * 2**19), FORM).status_code == 202
    assert len(_item(client)["json"]["body"]["payload"]) == 3 * 2**19
    answer = _call(client, b"&".join(b"a%d=1" % number for number in range(1001)), FORM)
    assert (answer.status_code, answer.json()) == (400, {"error": "the form is not valid"})
    assert "sandbox" in answer.headers["content-security-policy"]
    assert "-> 400: the form is not valid" in lines(caplog)[-1]


@pytest.mark.parametrize(("kind", "text"), [("text/plain; charset=windows-1250", "Příliš žluťoučký kůň"),
                                            ('text/plain; charset="ISO-8859-2"', "Příliš žluťoučký kůň"),
                                            ("text/plain", "Příliš žluťoučký kůň"), ("text/plain; charset=nonsense", "kůň")])
def test_a_text_is_read_in_the_charset_it_names(world, kind, text):
    client, *_ = world
    charset = {"windows-1250": "cp1250", "ISO-8859-2": "latin2"}.get(kind.rpartition("=")[2].strip('"'), "utf-8")
    assert _call(client, text.encode(charset), kind).status_code == 202
    assert _item(client)["json"]["body"] == text


def test_files_with_names_and_types_nobody_can_keep(world):
    client, *_ = world
    body = (b'--x\r\nContent-Disposition: form-data; name="f"; filename="+2AA-.txt"\r\nContent-Type: text/plain\r\n\r\n1\r\n'
            b'--x\r\nContent-Disposition: form-data; name="g"; filename="b.txt"\r\nContent-Type: text/\x00plain\r\n\r\n2\r\n--x--\r\n')
    from flowyard.files import clean_name

    assert clean_name("a\ud800b.txt") == "ab.txt"
    answer = _call(client, body, "multipart/form-data; boundary=x")
    assert answer.status_code in (202, 400)  # the parser may refuse the NUL; what it lets through is kept
    if answer.status_code == 202:
        assert _item(client)["binary"]["g"]["mime"] == "application/octet-stream"


def test_files_sent_under_one_name_are_all_there(world):
    """The last one replaced the others."""
    client, *_ = world
    client.post("/webhook/orders/new", data={"n": "1"}, files=[
        ("photo", ("one.png", b"1", "image/png")), ("photo_2", ("other.png", b"2", "image/png")),
        ("photo", ("two.png", b"3", "image/png")), ("photo", ("three.png", b"4", "image/png"))])
    assert {name: ref["name"] for name, ref in _item(client)["binary"].items()} == \
        {"photo": "one.png", "photo_2": "other.png", "photo_3": "two.png", "photo_4": "three.png"}


def test_a_name_given_thousands_of_times_costs_no_square(world):
    from starlette.requests import Request

    asked = Request({"type": "http", "query_string": b"&".join([b"a=1"] * 60_000), "headers": []})
    before = time.perf_counter()
    assert webhooks._query(asked) == {"a": ["1"] * 60_000}
    assert time.perf_counter() - before < 1.0 * slower()


def test_an_error_nobody_foresaw_is_answered_as_a_webhook_answers(world, monkeypatch, caplog):
    client, *_ = world
    caplog.set_level(logging.INFO)

    def broken(*_args, **_kwargs):
        raise LookupError("the reason")

    monkeypatch.setattr(webhooks.outside, "find", broken)
    first, second = (_call(client, b"{}", "application/json") for _ in range(2))
    assert (first.status_code, first.json()) == (500, {"error": "server_error"}) and second.status_code == 500
    assert "sandbox" in first.headers["content-security-policy"]
    [said] = [record for record in caplog.records if record.name == "flowyard.web.webhooks"]  # once a minute
    assert "-> 500: an unexpected LookupError" in said.getMessage() and said.exc_info is not None


def test_a_caller_that_goes_away_leaves_no_error(world, caplog):
    """A phone that loses its connection in the middle of an upload was an unhandled error with its traceback."""
    from starlette.requests import ClientDisconnect

    client, *_ = world

    async def gone():
        raise ClientDisconnect()
        yield  # never reached: it makes this an async generator

    for path in ("/webhook/orders/new", "/fill/nobody", "/approval/nobody"):
        caplog.clear()
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("starlette.requests.Request.stream", lambda self: gone())
            _call(client, b"a=1", FORM, path)
        assert not [record for record in caplog.records if record.levelno >= logging.WARNING], path


def test_a_credential_that_cannot_be_read_is_not_the_caller_s_fault(world, monkeypatch, caplog):
    """With the vault down the right signature heard `unauthorized`, for good with many senders, and the log blamed it."""
    from flowyard.credentials import runtime

    client, people, ids = world
    made = credential(client, people, ids, "secret", {"secret": "whsec_42"})
    deploy(client, people, ids, hooked("hmac", "signature", made))
    headers = {**JSON, "X-Signature-256": _signed("whsec_42", b"{}")}
    assert client.post("/webhook/orders/new", content=b"{}", headers=headers).status_code == 202

    def down(*_args, **_kwargs):
        raise StepFailed("The vault {name} does not answer.", name="Main")

    monkeypatch.setattr(runtime, "reader", down)
    answer = client.post("/webhook/orders/new", content=b"{}", headers=headers)
    assert (answer.status_code, answer.json()) == (503, {"error": "unavailable"}) and answer.headers["retry-after"]
    assert "-> 503: its credential cannot be read: The vault Main does not answer." in lines(caplog)[-1]


@pytest.mark.parametrize("header", ["X-Signature—256", "X-Signature-256​", "X Signature", "X-Signature:"])
def test_a_signature_s_header_must_be_a_header_s_name(header):
    from flowyard import webhook_auth

    step = {"type": "webhookTrigger", "params": {"auth": "hmac", "signature_header": header}, "credentials": {"signature": 1}}
    assert webhook_auth.unfinished(step) == [("signature_header", webhook_auth.NO_HEADER_NAME)]
    step["params"]["signature_header"] = " X-Hub-Signature-256 "
    assert webhook_auth.unfinished(step) == []


@pytest.mark.parametrize("size", [300_000, 1_300_000])
def test_the_answer_after_the_last_step_comes_whole_whatever_the_record_keeps(world, make_client, size):
    """It was read from the step's record: an item over the record's cap (Settings → Runs) was answered {} with 200."""
    from flowyard import instance_settings
    from flowyard.models import Execution

    client, people, ids = world
    with client.app.state.database.session() as db:
        instance_settings.set(db, "runs.data_store_kb", "64")
    deploy(client, people, ids, flow("after_last"))
    with_workers = make_client(workers=1)
    answer = with_workers.post("/webhook/orders/new", json={"n": 3, "text": "x" * size})
    assert answer.status_code == 200 and len(answer.json()["body"]["text"]) == size
    with client.app.state.database.session() as db:  # given to the call, then not kept
        assert db.get(Execution, runs(client)[-1].id).response is None


def test_an_answer_nobody_waits_for_any_more_is_not_kept(world, monkeypatch):
    from flowyard.models import Execution
    from flowyard.runs import workers

    client, people, ids = world
    deploy(client, people, ids, flow("after_last"))
    monkeypatch.setattr(webhooks, "WAIT_SECONDS", 0.0)
    assert client.post("/webhook/orders/new", json={"n": 1}).json() == {"status": "running"}
    run_id, state = runs(client)[-1].id, client.app.state
    pool = workers.Workers(state.database, state.settings, state.files, count=1)
    with state.database.session() as db:
        assert workers.queue.claim(db, "w", workers.utcnow()) == run_id
    assert pool._execute(run_id, "w").status == "success"
    with state.database.session() as db:
        run = db.get(Execution, run_id)
        assert run.status == "success" and run.response is None
