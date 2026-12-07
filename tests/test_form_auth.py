# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 29, Task 4 (spec 2026-11-30-flowyard-web-forms-design.md): a form that asks a name and password (set in the
step's window, kept hashed outside the definition, a cookie of that form for 12 hours, 10 wrong tries a minute), and a
form for Flowyard's users who may run the workflow (the run is theirs and says who sent it)."""
from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import select

from flowyard.models import AuditEvent, FormLogin, WorkflowVersion
from flowyard.runs import form_logins
from flowyard.web import form_pages
from tests._engine import definition, edge, node
from tests._world import API, sign_in
from tests.test_form_pages import token, world  # noqa: F401
from tests.test_webhooks import deploy, runs

FIELDS = [{"kind": "text", "label": "Name", "name": "name", "required": True, "hint": "", "options": []}]
PASSWORD = "form-pass-word-1"


@pytest.fixture(autouse=True)
def fresh_tries():
    """The tries of a form's sign-in are counted per process: each test starts with none."""
    form_pages.forget_tries()


def flow(auth, path="orders"):
    return definition([node("f", "formTrigger", "Form", {"path": path, "title": "Order", "fields": FIELDS, "auth": auth}),
                       node("s", "set", "Set", {"fields": [{"name": "x", "value": "1"}]}, 200)], [edge("f", "s")])


def set_login(client, people, ids, node_id="f", password=PASSWORD):
    with client.app.state.database.session() as db:
        form_logins.put(db, people["mia"], ids["Invoices"], node_id, "orders", password, ip=None)


def sign_in_form(client, address, username="orders", password=PASSWORD):
    return client.post(address, data={"csrf_token": token(client, address), "form_step": "sign_in",
                                      "username": username, "password": password}, follow_redirects=False)


def test_a_password_form_asks_and_lets_in(world):  # noqa: F811
    client, people, ids = world
    deploy(client, people, ids, flow("password"))
    set_login(client, people, ids)
    asked = client.get("/form/orders")
    assert asked.status_code == 401 and 'name="password"' in asked.text and 'name="name"' not in asked.text
    assert client.post("/form/orders", data={"csrf_token": token(client, "/form/orders"), "name": "Ada"}).status_code == 401
    wrong = sign_in_form(client, "/form/orders", password="nope")
    assert wrong.status_code == 401 and "flowyard_form_login" not in wrong.cookies
    right = sign_in_form(client, "/form/orders")
    assert right.status_code == 303 and right.headers["location"] == "/form/orders"
    assert 'name="name"' in client.get("/form/orders").text
    sent = client.post("/form/orders", data={"csrf_token": token(client, "/form/orders"), "name": "Ada"},
                       follow_redirects=False)
    assert sent.status_code == 303 and len(runs(client)) == 1


def test_a_cookie_of_another_form_or_an_old_password_is_not_enough(world):  # noqa: F811
    """Review Focus 3."""
    client, people, ids = world
    both = definition([node("f", "formTrigger", "Form", {"path": "orders", "title": "Order", "fields": FIELDS,
                                                           "auth": "password"}),
                       node("g", "formTrigger", "Other", {"path": "other", "title": "Other", "fields": FIELDS,
                                                            "auth": "password"})], [])
    deploy(client, people, ids, both)
    set_login(client, people, ids, "f")
    set_login(client, people, ids, "g")
    sign_in_form(client, "/form/orders")
    assert client.get("/form/other").status_code == 401  # one form's cookie, not the other's
    set_login(client, people, ids, "f", password="a-new-pass-word-2")
    assert client.get("/form/orders").status_code == 401  # a new password ends the old cookies


def test_ten_wrong_tries_a_minute(world):  # noqa: F811
    client, people, ids = world
    deploy(client, people, ids, flow("password"))
    set_login(client, people, ids)
    answers = [sign_in_form(client, "/form/orders", password=f"wrong-{n}").status_code for n in range(11)]
    assert answers[:10] == [401] * 10 and answers[10] == 429
    assert sign_in_form(client, "/form/orders").status_code == 429  # even the right one, for a minute


def test_the_password_is_never_kept_plain_or_shown(world, caplog):  # noqa: F811
    client, people, ids = world
    deploy(client, people, ids, flow("password"))
    sign_in(client, people["mia"])
    put = client.put(f"/api/v1/workflows/{ids['Invoices']}/form-login/f", headers=API,
                     json={"username": "orders", "password": PASSWORD})
    assert put.status_code == 200 and put.json() == {"username": "orders", "password_set": True}
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/form-login/f").json() == \
        {"username": "orders", "password_set": True}
    with client.app.state.database.session() as db:
        row = db.scalar(select(FormLogin))
        assert PASSWORD not in row.password_hash
        assert PASSWORD not in json.dumps([v.definition for v in db.scalars(select(WorkflowVersion))])
        assert PASSWORD not in json.dumps([e.details for e in db.scalars(select(AuditEvent))])
    assert PASSWORD not in caplog.text
    sign_in(client, people["otto"])  # no editor of it
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/form-login/f").status_code in (403, 404)
    short = client.put(f"/api/v1/workflows/{ids['Invoices']}/form-login/f", headers=API,
                       json={"username": "x", "password": "y"})
    assert short.status_code in (403, 404)


def test_users_sign_in_and_come_back(world):  # noqa: F811
    client, people, ids = world
    deploy(client, people, ids, flow("users"))
    away = client.get("/form/orders", follow_redirects=False)
    assert away.status_code == 303 and away.headers["location"] == "/login?next=%2Fform%2Forders"
    sign_in(client, people["mia"])
    assert 'name="name"' in client.get("/form/orders").text


def test_one_who_may_not_run_it_is_refused_at_the_send(world):  # noqa: F811
    """Review Focus 5: Otto sees nothing of Finance; Mia loses the role between opening and sending."""
    from tests._world import set_role

    client, people, ids = world
    deploy(client, people, ids, flow("users"))
    sign_in(client, people["otto"])
    refused = client.get("/form/orders")
    assert refused.status_code == 403 and "You may not use this form." in refused.text
    sign_in(client, people["mia"])
    form_token = token(client, "/form/orders")
    set_role(client.app.state.database, ids["finance"], people["mia"], "viewer")
    sent = client.post("/form/orders", data={"csrf_token": form_token, "name": "Ada"})
    assert sent.status_code == 403 and runs(client) == []


def test_the_run_says_who_sent_it(world):  # noqa: F811
    client, people, ids = world
    deploy(client, people, ids, flow("users"))
    sign_in(client, people["mia"])
    client.post("/form/orders", data={"csrf_token": token(client, "/form/orders"), "name": "Ada"})
    [run] = runs(client)
    assert run.triggered_by == people["mia"].id
    assert run.start_items[0]["json"]["submitted_by"] == {"id": people["mia"].id, "name": "Mia",
                                                          "email": people["mia"].email}
    assert re.fullmatch(r"\d+", str(run.id))
