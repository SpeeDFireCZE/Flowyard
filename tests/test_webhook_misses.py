# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 75, task 1 (the owner, 9. 12. 2026: a call inside a cluster never reached the flow and left no trace): a
webhook call that runs nothing is one line in the log, with why in words and the caller's address; never its body,
query, headers or token; the same address and answer at most once a minute, the lines of a minute capped, the
addresses remembered bounded."""
from __future__ import annotations

import logging

import pytest

from flowyard.web import webhook_misses
from tests._world import build
from tests.test_webhooks import deploy


LOGGER = "flowyard.web.webhooks"


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def lines(caplog):
    return [record.getMessage() for record in caplog.records if record.name == LOGGER]


def test_each_refusal_says_why(world, caplog):
    client, people, ids = world
    caplog.set_level(logging.INFO, logger=LOGGER)
    deploy(client, people, ids, uat=True, production=False)
    assert client.post("/webhook/orders/new?secret=q-value", json={"n": "body-value"},
                       headers={"X-Secret": "header-value"}).status_code == 404
    assert client.post("/webhook-uat/nobody/here", json={}).status_code == 404
    assert client.get("/webhook-uat/orders/new").status_code == 405
    assert client.post("/webhook-test/orders/new", json={}).status_code == 404
    said = lines(caplog)
    assert len(said) == 4, said
    assert "production POST /webhook/orders/new -> 404: its environment is off" in said[0]
    assert "uat POST /webhook-uat/nobody/here -> 404: no workflow holds this path" in said[1]
    assert "uat GET /webhook-uat/orders/new -> 405: another method than its step's" in said[2]
    assert "test POST /webhook-test/orders/new -> 404: nobody listens on it" in said[3]
    assert all("from testclient" in one for one in said)
    text = "\n".join(said)
    assert not any(secret in text for secret in ("q-value", "body-value", "header-value", "secret="))


def test_a_caller_not_proven_is_said_without_its_token(world, caplog):  # Review Focus 1
    from tests.test_webhook_tokens import GUARDED

    client, people, ids = world
    caplog.set_level(logging.INFO, logger=LOGGER)
    deploy(client, people, ids, GUARDED)
    assert client.post("/webhook/orders/new", json={}, headers={"Authorization": "Bearer fy_wh_wrong-one"}) \
        .status_code == 401
    [said] = lines(caplog)
    assert "-> 401: the caller did not prove itself" in said and "fy_wh_wrong-one" not in said


def test_a_run_that_starts_is_not_logged(world, caplog):
    client, people, ids = world
    caplog.set_level(logging.INFO, logger=LOGGER)
    deploy(client, people, ids)
    assert client.post("/webhook/orders/new", json={"n": 1}).status_code == 202
    assert lines(caplog) == []


def test_the_same_address_once_a_minute_the_others_counted(caplog):  # Review Focus 2
    caplog.set_level(logging.INFO, logger=LOGGER)
    misses = webhook_misses.Misses()
    for at in (0, 10, 20, 61):
        misses.note("production", "a", "POST", 404, "why", "10.0.0.1", at)
    said = lines(caplog)
    assert len(said) == 2 and "and 2 more since the last line" in said[1]


def test_a_scan_of_paths_is_capped_and_remembered_bounded(caplog, monkeypatch):  # Review Focus 2
    caplog.set_level(logging.INFO, logger=LOGGER)
    monkeypatch.setattr(webhook_misses, "KEYS", 50)
    misses = webhook_misses.Misses()
    for number in range(webhook_misses.LINES_A_MINUTE + 20):
        misses.note("production", f"scan/{number}", "POST", 404, "why", "10.0.0.1", 5)
    assert len(lines(caplog)) == webhook_misses.LINES_A_MINUTE
    misses.note("production", "later", "POST", 404, "why", "10.0.0.1", 70)
    assert "20 lines held back" in lines(caplog)[-1]
    assert len(misses.seen) <= 50


def test_a_long_path_is_cut(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    webhook_misses.Misses().note("production", "x" * 500, "POST", 404, "why", "10.0.0.1", 0)
    assert len(lines(caplog)[0]) < 300


# Security review of 1.1.2 (M6, M7): a scan of unknown paths has its own lines, so a real refusal is still said; the
# remembered key is the cut path; a character that is not printable is written as its escape.
def test_a_scan_of_unknown_paths_never_hides_a_known_address(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    misses = webhook_misses.Misses()
    for number in range(200):
        misses.note("production", f"scan/{number}", "POST", 404, "why", "10.0.0.9", 5, known=False)
    assert len(lines(caplog)) == webhook_misses.UNKNOWN_A_MINUTE
    assert misses.note("production", "orders/new", "POST", 401, "the caller did not prove itself", "10.0.0.2", 6)
    assert "orders/new -> 401" in lines(caplog)[-1]


def test_the_key_is_the_cut_path_and_odd_characters_are_escaped(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    misses = webhook_misses.Misses()
    misses.note("production", "x" * 10_000, "POST", 404, "why", "10.0.0.1", 0)
    assert all(len(key[1]) <= webhook_misses.PATH_MOST + 1 for key in misses.seen)
    misses.note("production", "evil‮name\x9bx", "POST", 404, "why", "10.0.0.1", 0)
    said = lines(caplog)[-1]
    assert "‮" not in said and "\x9b" not in said and "\\u202e" in said and "\\x9b" in said
