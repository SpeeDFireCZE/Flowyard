# SPDX-License-Identifier: AGPL-3.0-or-later
"""One send of a form is one run, whatever happens on its way (audit of 24. 12. 2026): a double click, a reload when the
answer got lost, a version saved meanwhile, a database that refuses; its files up to the instance's limit; and the
tries of its password counted for the networks a client may take addresses from."""
from __future__ import annotations

import html
import re

import pytest
from sqlalchemy import select

from flowyard import instance_settings, maintenance, workflow_versions
from flowyard.engine import StepFailed
from flowyard.models import FormSend, RunFile
from flowyard.runs import form_logins, form_sends, webhook_tests
from flowyard.web import form_pages, outside
from tests._engine import definition, edge, node
from tests._world import build
from tests.test_fill_pages import waiting
from tests.test_webhook_auth import credential
from tests.test_webhooks import deploy, meanwhile, runs

NAME = {"kind": "text", "label": "Name", "name": "name", "required": True, "hint": "", "options": []}
SCAN = {"kind": "file", "label": "Scan", "name": "scan", "required": False, "hint": "", "options": []}


def _form(*fields, second=None, credentials=None, **params):
    start = node("f", "formTrigger", "Form", {"path": "orders", "title": "Order", "fields": list(fields) or [NAME], **params})
    if credentials:
        start["credentials"] = credentials
    return definition([start, second or node("s", "set", "Set", {"fields": [{"name": "x", "value": "1"}]}, 200)],
                      [edge("f", "s")])


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    deploy(client, people, ids, _form())
    return client, people, ids


def _page(client, path="/form/orders"):
    """What the page sends by itself: the hidden fields of a form just opened."""
    return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', client.get(path).text))


def _send(client, data, **more):
    return client.post("/form/orders", data=data, follow_redirects=False, **more)


def test_the_same_page_sent_twice_is_one_send(world):
    """A double click ordered twice."""
    client, *_ = world
    page = {**_page(client), "name": "Ada"}
    first, second = _send(client, page), _send(client, page)
    assert (first.status_code, second.status_code) == (303, 303)
    assert first.headers["location"] == second.headers["location"] and len(runs(client)) == 1
    assert client.get(second.headers["location"]).status_code == 200  # the page of the first opens
    corrected = _send(client, {**page, "name": "Bob"})  # Back, another answer: another send
    assert corrected.headers["location"] != first.headers["location"] and len(runs(client)) == 2
    _send(client, {**_page(client), "name": "Ada"})  # the form opened again: another one
    assert len(runs(client)) == 3


@pytest.mark.database
def test_the_other_click_that_comes_at_the_same_moment_is_the_same_send(world, monkeypatch):
    """Neither finds the other's send before its own: the unique id decides, and the loser leaves no run."""
    client, *_ = world
    page, blind = {**_page(client), "name": "Ada"}, [True]
    first = _send(client, page)
    real = form_sends.find
    monkeypatch.setattr(form_sends, "find", lambda *args: None if blind and blind.pop() else real(*args))
    second = _send(client, page)
    assert second.status_code == 303 and second.headers["location"] == first.headers["location"]
    assert len(runs(client)) == 1


def test_a_send_that_cannot_be_kept_starts_nothing(world, monkeypatch):
    """The run was started before its send was kept: the person saw an error, sent it again, and it ran twice."""
    client, *_ = world

    def broken(*_args, **_kwargs):
        raise OSError("no space")

    page = {**_page(client), "name": "Ada"}
    with monkeypatch.context() as patch:
        patch.setattr(form_sends, "make", broken)
        assert _send(client, page).status_code == 500
    assert runs(client) == []
    assert _send(client, page).status_code == 303 and len(runs(client)) == 1


def test_files_up_to_the_instance_s_limit_go_with_the_form(world):
    """Over 2 MB the person got a white page with {"error":"too_large"}, whatever Settings allowed."""
    client, people, ids = world
    deploy(client, people, ids, _form(NAME, SCAN))
    with client.app.state.database.session() as db:
        instance_settings.set(db, "runs.file_max_mb", "4")
    page = client.get("/form/orders").text
    assert f'data-files-max="{4 * 2**20}"' in page and "4 MB together at most." in html.unescape(page)
    sent = _send(client, {**_page(client), "name": "Ada"}, files={"scan": ("a.pdf", b"x" * (3 * 2**20), "application/pdf")})
    assert sent.status_code == 303 and runs(client)[-1].start_items[0]["binary"]["scan"]["size"] == 3 * 2**20
    refused = _send(client, {**_page(client), "name": "Ada"}, files={"scan": ("b.pdf", b"x" * (7 * 2**20), "application/pdf")})
    assert refused.status_code == 413 and "The form is too big." in html.unescape(refused.text) and "<form" in refused.text


def test_a_form_without_a_file_field_and_a_stranger_send_no_big_files(world):
    client, people, ids = world
    big = {"scan": ("a.pdf", b"x" * (3 * 2**20), "application/pdf")}
    assert _send(client, {**_page(client), "name": "Ada"}, files=big).status_code == 413
    deploy(client, people, ids, _form(NAME, SCAN, auth="password"))
    refused = _send(client, {"name": "Ada"}, files=big)  # not signed in to the form
    assert refused.status_code == 401 and "password" in refused.text and runs(client) == []


def test_the_file_of_a_form_a_run_waits_for_may_be_big_too(world):
    client, _people, ids = world
    run_id, token = waiting(client, ids)
    data = {**_page(client, f"/fill/{token}"), "city": "Brno"}
    sent = client.post(f"/fill/{token}", data=data, files={"photo": ("me.png", b"x" * (3 * 2**20), "image/png")})
    assert sent.status_code == 200 and "Thanks" in sent.text
    with client.app.state.database.session() as db:
        assert db.scalar(select(RunFile.size).where(RunFile.execution_id == run_id)) == 3 * 2**20


def test_a_fill_that_fails_leaves_no_file_behind(world, monkeypatch):
    client, _people, ids = world
    run_id, token = waiting(client, ids)

    def broken(*_args, **_kwargs):
        raise OSError("no space")

    monkeypatch.setattr("flowyard.runs.approvals.fill", broken)
    data = {**_page(client, f"/fill/{token}"), "city": "Brno"}
    failed = client.post(f"/fill/{token}", data=data, files={"photo": ("me.png", b"x", "image/png")})
    assert failed.status_code == 500
    assert [path for path in client.app.state.files.root.rglob("*") if path.is_file()] == []


def test_a_version_saved_while_the_form_was_sent_takes_it_unless_it_asks_for_something_else(world, monkeypatch):
    """"There is no such form here." with everything typed gone."""
    client, people, ids = world

    def save(fields):
        return lambda db: workflow_versions.save(
            db, people["mia"], ids["Invoices"], target="production",
            base_version=max(one["number"] for one in workflow_versions.history(db, people["mia"], ids["Invoices"])),
            definition=_form(*fields, second=node("s", "set", "Other", {"fields": [{"name": "x", "value": "2"}]}, 200)))

    page = {**_page(client), "name": "Ada"}
    meanwhile(client, monkeypatch, save([NAME]))
    assert _send(client, page).status_code == 303 and [run.version_number for run in runs(client)] == [3]
    meanwhile(client, monkeypatch, save([NAME, {**NAME, "label": "City", "name": "city"}]))
    asked = _send(client, {**_page(client), "name": "Bob"})
    text = html.unescape(asked.text)
    assert asked.status_code == 409 and "The form changed while you filled it in." in text
    assert 'value="Bob"' in text and 'name="city"' in text and len(runs(client)) == 1


def test_a_form_says_so_while_its_check_cannot_be_asked_or_the_database_moves(world, monkeypatch, caplog):
    client, people, ids = world

    def down(*_args, **_kwargs):
        raise StepFailed("The vault does not answer.")

    page = {**_page(client), "name": "Ada"}
    monkeypatch.setattr(maintenance, "on", lambda: True)
    monkeypatch.setattr("flowyard.web.GuardMiddleware.__call__", _through)
    moving = _send(client, page)
    assert moving.status_code == 503 and maintenance.MOVING in html.unescape(moving.text) and 'value="Ada"' in moving.text
    monkeypatch.setattr(maintenance, "on", lambda: False)
    made = credential(client, people, ids, "secret", {"secret": "k"})
    deploy(client, people, ids, _form(captcha="turnstile", turnstile_site_key="0x", credentials={"turnstile": made}))
    monkeypatch.setattr("flowyard.credentials.runtime.reader", down)
    asked = _send(client, page)
    assert asked.status_code == 503 and "cannot be sent right now" in asked.text and 'value="Ada"' in asked.text
    assert "The vault does not answer." in caplog.text and runs(client) == []


async def _through(self, scope, receive, send):
    """The guard let the request in before the move began."""
    await self.app(scope, receive, send)


def test_a_redirect_to_a_broken_address_is_refused_not_an_error():
    assert not form_pages._allowed_address("http://[x") and form_pages._allowed_address("https://[::1]/x")


def test_the_password_s_tries_count_for_the_network_a_client_takes_addresses_from(world, monkeypatch):
    """An IPv6 /48 costs nothing and has 65 536 of the /64s that were counted."""
    client, people, ids = world
    deploy(client, people, ids, _form(auth="password"))
    with client.app.state.database.session() as db:
        form_logins.put(db, people["mia"], ids["Invoices"], "f", "orders", "form-pass-word-1", ip=None)
    addresses = iter(f"2001:db8:1:{number:x}::1" for number in range(0, 0x10000, 0x100))
    monkeypatch.setattr(form_pages, "client_ip", lambda request: next(addresses))
    page = _page(client)

    def tried(password):
        return _send(client, {**page, "form_step": "sign_in", "username": "orders", "password": password}).status_code

    assert [tried("wrong") for _ in range(60)].count(401) == 40  # four times a client's ten
    monkeypatch.setattr(form_pages, "client_ip", lambda request: "192.0.2.7")
    assert [tried("form-pass-word-1") for _ in range(12)] == [303] * 12  # who knows it is never counted


def test_a_test_address_answers_once_even_when_its_run_is_deleted(world):
    """The listener was spent by its run's number, which goes with the run."""
    from flowyard.models import Execution

    client, people, ids = world
    with client.app.state.database.session() as db:
        webhook_tests.listen(db, people["mia"], ids["Invoices"], node_id="f", definition=_form())
    data = {**_page(client, "/form-test/orders"), "name": "Ada"}
    assert client.post("/form-test/orders", data=data, follow_redirects=False).status_code == 303
    with client.app.state.database.session() as db:
        db.delete(db.get(Execution, runs(client)[-1].id))
    assert isinstance(outside.find(client.app.state.database, "test", "form", "orders"), str)
    assert client.get("/form-test/orders").status_code == 404
    with client.app.state.database.session() as db:
        assert db.scalars(select(FormSend)).one().execution_id is None
