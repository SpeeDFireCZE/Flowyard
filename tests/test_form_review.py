# SPDX-License-Identifier: AGPL-3.0-or-later
"""The review of plan 29 (3. 12.): Form ending's redirect as a page (a form's CSP), a copy without the form's path,
the tries per network, a run deleted, reserved names, a JSON body, a path with "sent", no cache, the run choices, and
the logins of steps gone."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import delete, select

from flowyard import definitions, workflows
from flowyard.models import Execution, FormLogin
from flowyard.runs import form_logins
from flowyard.web import form_pages
from tests._engine import definition, node
from tests.test_form_pages import token, world  # noqa: F401
from tests.test_form_sent import finish, flow, send
from tests.test_webhooks import deploy, runs

FIELDS = [{"kind": "text", "label": "Name", "name": "name", "required": True, "hint": "", "options": []}]


@pytest.fixture(autouse=True)
def fresh_tries():
    form_pages.forget_tries()


def test_a_redirect_is_a_page_that_goes_on(world):  # noqa: F811
    """1: a 303 to another site right after the send is still the form's submission, which form-action 'self'
    blocks: the page goes on by itself (a refresh) and by a link."""
    client, people, ids = world
    deploy(client, people, ids, flow())
    address = send(client)
    finish(client, response={"form": {"mode": "redirect", "url": "https://example.com/done?a=1&b=2"}})
    page = client.get(address, follow_redirects=False)
    assert page.status_code == 200
    assert 'content="0; url=https://example.com/done?a=1&amp;b=2"' in page.text
    assert 'href="https://example.com/done?a=1&amp;b=2"' in page.text


def test_a_copy_has_no_form_path(world):  # noqa: F811
    """2."""
    client, people, ids = world
    deploy(client, people, ids, flow())
    with client.app.state.database.session() as db:
        copy_id = workflows.duplicate(db, people["mia"], ids["Invoices"]).id
        from flowyard import workflow_versions
        copied = workflow_versions.latest(db, people["mia"], copy_id)[0].definition
    assert [n["params"].get("path") for n in copied["nodes"] if n["type"] == "formTrigger"] == [""]


def test_wrong_tries_count_by_network(world, monkeypatch):  # noqa: F811
    """3: an IPv6 /64 is one client, as the sign-in's limits count it."""
    client, people, ids = world
    deploy(client, people, ids, definition([node("f", "formTrigger", "Form", {"path": "orders", "title": "Order",
                                                                              "fields": FIELDS, "auth": "password"})], []))
    with client.app.state.database.session() as db:
        form_logins.put(db, people["mia"], ids["Invoices"], "f", "orders", "form-pass-word-1", ip=None)
    addresses = iter(f"2001:db8:1:2::{n:x}" for n in range(1, 30))
    monkeypatch.setattr(form_pages, "client_ip", lambda request: next(addresses))
    answers = [client.post("/form/orders", data={"csrf_token": token(client, "/form/orders"), "form_step": "sign_in",
                                                 "username": "orders", "password": "wrong"}).status_code
               for _ in range(11)]
    assert answers[-1] == 429


def test_a_run_deleted_is_a_send_done(world):  # noqa: F811
    """4: only a finished run is deleted (the upkeep, by hand)."""
    client, people, ids = world
    deploy(client, people, ids, flow())
    address = send(client)
    with client.app.state.database.session() as db:
        db.execute(delete(Execution))
    assert client.get(address + "/state").json()["state"] == "sent"


@pytest.mark.parametrize("name", ["csrf_token", "form_step", "submitted_by"])
def test_names_flowyard_uses_are_refused(name):
    """5."""
    fields = [dict(FIELDS[0], name=name)]
    errors, _warnings = definitions.check(definition([node("f", "formTrigger", "Form", {"path": "x", "fields": fields})],
                                                     []), full=False)
    assert [(problem.node_id, problem.field) for problem in errors] == [("f", "fields")]


def test_a_json_body_is_no_send(world):  # noqa: F811
    """6: never a 500."""
    client, people, ids = world
    deploy(client, people, ids, flow())
    sent = client.post("/form/orders", json={"csrf_token": token(client, "/form/orders"), "name": 5})
    assert sent.status_code in (400, 415) and runs(client) == []


def test_a_form_path_with_sent_is_refused():
    """7: <path>/sent/<id> is a send's page."""
    errors, _warnings = definitions.check(definition([node("f", "formTrigger", "Form", {"path": "orders/sent/2026",
                                                                                        "fields": FIELDS})], []), full=False)
    assert [(problem.node_id, problem.field) for problem in errors] == [("f", "path")]


def test_a_send_s_pages_are_not_kept_by_the_browser(world):  # noqa: F811
    """8: the ending shows the run's data; a shared computer's Back must not."""
    client, people, ids = world
    deploy(client, people, ids, flow())
    address = send(client)
    assert "no-store" in client.get(address).headers.get("cache-control", "")
    assert "no-store" in client.get(address + "/state").headers.get("cache-control", "")


def test_a_production_form_is_started_by_its_address(world):  # noqa: F811
    """9: the workflow's page says a form starts it; its UAT is listened for, as a Webhook's."""
    from flowyard.web.workflows import _run_choices

    client, people, ids = world
    deploy(client, people, ids, flow())
    with client.app.state.database.session() as db:
        found = _run_choices(db.get(workflows.Workflow, ids["Invoices"]))
    assert found["by_address"] and found["listen"] == "f"


def test_the_login_of_a_step_gone_is_tidied(world):  # noqa: F811
    """10: as a Webhook's tokens: a step neither UAT nor production holds, set more than a day ago."""
    client, people, ids = world
    deploy(client, people, ids, flow())
    with client.app.state.database.session() as db:
        form_logins.put(db, people["mia"], ids["Invoices"], "gone", "x", "form-pass-word-1", ip=None)
        form_logins.put(db, people["mia"], ids["Invoices"], "f", "x", "form-pass-word-1", ip=None)
        for row in db.scalars(select(FormLogin)):
            row.updated_at -= timedelta(days=2)
    deploy(client, people, ids, flow())
    with client.app.state.database.session() as db:
        assert db.scalars(select(FormLogin.node_id)).all() == ["f"]
