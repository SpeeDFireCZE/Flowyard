# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 29, Task 2 (spec 2026-11-30-flowyard-web-forms-design.md): a form's page at /form/<path> (production),
/form-uat/<path> and /form-test/<path>; a send checked field by field, run once with its values and files, and
sent on to the page that waits for its run."""
from __future__ import annotations

import html
import re

import pytest
from sqlalchemy import select

from flowyard.models import Execution, FormSend, RunFile
from flowyard.runs import webhook_tests
from tests._engine import definition, edge, node
from tests._world import build
from tests.test_webhooks import deploy, runs

FIELDS = [
    {"kind": "text", "label": "Name", "name": "name", "required": True, "hint": "Your full name", "options": []},
    {"kind": "email", "label": "E-mail", "name": "email", "required": False, "hint": "", "options": []},
    {"kind": "number", "label": "Pieces", "name": "pieces", "required": False, "hint": "", "options": []},
    {"kind": "date", "label": "When", "name": "when", "required": False, "hint": "", "options": []},
    {"kind": "choice", "label": "Model", "name": "model", "required": False, "hint": "", "options": ["ThinkPad", "Mac"]},
    {"kind": "long_text", "label": "Note", "name": "note", "required": False, "hint": "", "options": []},
    {"kind": "checkbox", "label": "I agree", "name": "agree", "required": True, "hint": "", "options": []},
    {"kind": "file", "label": "Invoice", "name": "invoice", "required": False, "hint": "", "options": []},
]
FORM = definition([node("f", "formTrigger", "Form", {"path": "orders", "title": "Order a laptop",
                                                     "description": "We answer within a day.", "fields": FIELDS}),
                   node("s", "set", "Set", {"fields": [{"name": "seen", "value": "1"}]}, 200)], [edge("f", "s")])
GOOD = {"name": "Ada", "email": "ada@example.com", "pieces": "2", "when": "2026-12-24", "model": "Mac",
        "note": "Line one\nline two", "agree": "on"}


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def token(client, path):
    found = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert found, path
    return found.group(1)


def test_each_address_serves_its_version_while_on(world):
    client, people, ids = world
    deploy(client, people, ids, FORM, uat=True)
    for address in ("/form/orders", "/form-uat/orders", "/form/ORDERS/"):
        page = client.get(address)
        assert page.status_code == 200, address
        text = html.unescape(page.text)
        assert "Order a laptop" in text and "We answer within a day." in text and "Your full name" in text
        assert 'name="model"' in text and ">Mac<" in text and 'type="file"' in text
    assert client.get("/form/elsewhere").status_code == 404
    assert client.get("/form-test/orders").status_code == 404  # nobody listens
    deploy(client, people, ids, FORM, uat=False, production=False)
    assert client.get("/form/orders").status_code == 404 and client.get("/form-uat/orders").status_code == 404


def test_each_field_kind_is_checked_and_a_refused_send_keeps_what_was_typed(world):
    client, people, ids = world
    deploy(client, people, ids, FORM)
    sent = client.post("/form/orders", data={"csrf_token": token(client, "/form/orders"), "name": "",
                                             "email": "nobody", "pieces": "two", "when": "24. 12.",
                                             "model": "Dell", "note": "Kept <b>"})
    assert sent.status_code == 422
    text = html.unescape(sent.text)
    for said in ("Fill this in.", "An e-mail address such as ada@example.com.", "A number.", "A date.",
                 "Choose one of the options.", "Tick this."):
        assert said in text, said
    assert 'value="nobody"' in sent.text and "Kept &lt;b&gt;" in sent.text and runs(client) == []
    # each problem under its field, and the summary's links land on them
    assert re.search(r'id="field-form-name"[^>]*aria-invalid="true"|aria-invalid="true"[^>]*id="field-form-name"', sent.text)
    assert all(f'id="{target}"' in sent.text for target in re.findall(r'href="#([^"]+)"', sent.text))


def test_a_send_runs_once_with_its_item_and_files(world):
    client, people, ids = world
    deploy(client, people, ids, FORM)
    sent = client.post("/form/orders", data={"csrf_token": token(client, "/form/orders"), **GOOD},
                       files={"invoice": ("bill.pdf", b"%PDF-1.4 bill", "application/pdf")}, follow_redirects=False)
    assert sent.status_code == 303 and re.fullmatch(r"/form/orders/sent/[A-Za-z0-9_-]{40,}", sent.headers["location"])
    assert "flowyard_form_send" in sent.cookies
    [run] = runs(client)
    item = run.start_items[0]
    assert item["json"] == {"name": "Ada", "email": "ada@example.com", "pieces": 2, "when": "2026-12-24",
                            "model": "Mac", "note": "Line one\nline two", "agree": True}
    assert item["binary"]["invoice"]["name"] == "bill.pdf"
    with client.app.state.database.session() as db:
        assert db.scalar(select(RunFile.name).where(RunFile.execution_id == run.id)) == "bill.pdf"
        send = db.scalar(select(FormSend))
        assert (send.execution_id, send.environment, send.path) == (run.id, "production", "orders")


def test_a_send_without_the_form_token_is_refused(world):
    client, people, ids = world
    deploy(client, people, ids, FORM)
    client.get("/form/orders")
    assert client.post("/form/orders", data={"csrf_token": "forged", **GOOD}).status_code == 403
    assert runs(client) == []


def test_too_big_is_said_on_the_form(world, monkeypatch):
    """Review Focus 2: the form again in its own look (413), never the webhook's JSON."""
    from flowyard.web import webhooks

    client, people, ids = world
    deploy(client, people, ids, FORM)
    monkeypatch.setattr(webhooks, "MAX_BODY", 200)
    sent = client.post("/form/orders", data={"csrf_token": token(client, "/form/orders"), **GOOD, "note": "x" * 5000})
    assert sent.status_code == 413 and "The form is too big." in html.unescape(sent.text) and "<form" in sent.text
    assert runs(client) == []


def test_the_test_address_answers_once_while_listening(world):
    client, people, ids = world
    with client.app.state.database.session() as db:
        webhook_tests.listen(db, people["mia"], ids["Invoices"], node_id="f", definition=FORM)
    assert client.get("/form-test/orders").status_code == 200
    sent = client.post("/form-test/orders", data={"csrf_token": token(client, "/form-test/orders"), **GOOD},
                       follow_redirects=False)
    assert sent.status_code == 303 and sent.headers["location"].startswith("/form-test/orders/sent/")
    [run] = runs(client)
    assert (run.environment, run.triggered_by) == ("uat", people["mia"].id)
    assert client.get("/form-test/orders").status_code == 404  # one send
    with client.app.state.database.session() as db:
        assert db.get(Execution, run.id).start_items[0]["json"]["name"] == "Ada"
