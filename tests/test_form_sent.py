# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 29, Task 3 (spec 2026-11-30-flowyard-web-forms-design.md): the page a send waits on follows its run and shows
what Form ending set (a page as text, or a redirect to http or https only); only its browser opens it, for 24 hours;
a reload never sends again."""
from __future__ import annotations

import html
import re
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from flowyard.models import Execution, FormSend
from flowyard.runs import form_sends, upkeep
from tests._engine import definition, edge, node
from tests.test_form_pages import token
from tests.test_webhooks import deploy, runs

FIELDS = [{"kind": "text", "label": "Name", "name": "name", "required": True, "hint": "", "options": []}]


def flow(**ending):
    start = node("f", "formTrigger", "Form", {"path": "orders", "title": "Order", "fields": FIELDS})
    if not ending:
        return definition([start, node("s", "set", "Set", {"fields": [{"name": "x", "value": "1"}]}, 200)],
                          [edge("f", "s")])
    return definition([start, node("e", "formEnding", "End", ending, 200)], [edge("f", "e")])


def send(client, name="Ada"):
    sent = client.post("/form/orders", data={"csrf_token": token(client, "/form/orders"), "name": name},
                       follow_redirects=False)
    assert sent.status_code == 303
    return sent.headers["location"]


def finish(client, *, status="success", response=None):
    """The run's end as a worker leaves it (the tests run no worker)."""
    with client.app.state.database.session() as db:
        db.execute(update(Execution).values(status=status, response=response))


def age(client, hours=25):
    """Every send older by `hours`."""
    with client.app.state.database.session() as db:
        for send in db.scalars(select(FormSend)):
            send.created_at -= timedelta(hours=hours)


def state(client, address):
    return re.search(r'data-form-state="(\w+)"', client.get(address).text).group(1)


def test_the_sent_page_follows_the_run(world):
    client, people, ids = world
    deploy(client, people, ids, flow(mode="page", title="Thank you, {{ json.name }}", text="Line one\nline two"))
    address = send(client)
    working = client.get(address)
    assert working.status_code == 200 and "Working on it" in working.text and 'http-equiv="refresh"' in working.text
    assert state(client, address) == "working"
    finish(client, response={"form": {"mode": "page", "title": "Thank you, Ada", "text": "Line one\nline two",
                                      "start_again": True, "label": "Another"}})
    ending = html.unescape(client.get(address).text)
    assert "Thank you, Ada" in ending and "Line one" in ending and 'href="/form/orders"' in client.get(address).text
    assert "Another" in ending and "refresh" not in ending and state(client, address) == "ending"
    finish(client, response={"form": {"mode": "redirect", "url": "https://example.com/done"}})
    away = client.get(address, follow_redirects=False)  # a page that goes on (review of plan 29, 1)
    assert away.status_code == 200 and 'content="0; url=https://example.com/done"' in away.text
    finish(client, response=None)
    assert "Sent." in client.get(address).text and state(client, address) == "sent"
    finish(client, status="error")
    failed = client.get(address).text
    assert "Something went wrong. Try again later." in failed and state(client, address) == "failed"


def test_the_pages_after_a_send_tell_the_form_s_page_how_it_is(world):
    """For Back (plan 83; static/js/form.js, tested in the walk): while the run works it leads to what comes out, then to an
    empty form. The name of the form's address on both pages has to be the same one."""
    client, people, ids = world
    deploy(client, people, ids, flow())
    address = send(client)
    action = re.search(r'<form method="post" action="([^"]+)"', client.get("/form/Orders").text).group(1)
    working = client.get(address).text
    assert f'data-form-state="working" data-form-of="{action}"' in working and "/static/js/form.js" in working
    assert address.startswith(f"{action}/sent/")
    finish(client)
    assert f'data-form-state="sent" data-form-of="{action}"' in client.get(address).text
    age(client)  # nobody keeps it any more: Back would lead here again and again
    gone = client.get(address)
    assert gone.status_code == 404 and f'data-form-of="{action}"' in gone.text and "data-form-state" not in gone.text
    nowhere = client.get("/form/nowhere").text
    assert "data-form-of" not in nowhere and "form.js" not in nowhere


def test_another_browser_or_an_old_send_gets_404(world, make_client):
    client, people, ids = world
    deploy(client, people, ids, flow())
    address = send(client)
    other = make_client()
    assert other.get(address).status_code == 404 and client.get(address + "/more").status_code == 404
    age(client)
    assert client.get(address).status_code == 404
    with client.app.state.database.session() as db:
        assert form_sends.forget_old(db, form_sends.utcnow()) == 1


def test_a_reload_never_sends_again(world):
    client, people, ids = world
    deploy(client, people, ids, flow())
    address = send(client)
    for _ in range(3):
        client.get(address)
    assert len(runs(client)) == 1


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "//elsewhere.example/x", "ftp://x/y", ""])
def test_the_ending_s_text_is_text_and_a_bad_redirect_is_refused(world, url):
    """Review Focus 4."""
    client, people, ids = world
    deploy(client, people, ids, flow())
    address = send(client)
    finish(client, response={"form": {"mode": "page", "title": "<script>x</script>", "text": "<b>bold</b>",
                                      "start_again": False, "label": ""}})
    page = client.get(address).text
    assert "<script>x</script>" not in page and "&lt;script&gt;" in page and "&lt;b&gt;bold" in page
    assert 'href="/form/orders"' not in page  # no Start again
    finish(client, response={"form": {"mode": "redirect", "url": url}})
    refused = client.get(address, follow_redirects=False)
    assert refused.status_code == 200 and "This address is not allowed." in html.unescape(refused.text)


def test_a_send_follows_its_run_after_the_form_changed(world):
    """Review Focus 1: the form switched off or removed meanwhile; its address answers 404, the send's page goes on."""
    client, people, ids = world
    deploy(client, people, ids, flow())
    address = send(client)
    deploy(client, people, ids, definition([node("m", "manualTrigger", "Start")], []), production=False)
    assert client.get("/form/orders").status_code == 404
    finish(client, response={"form": {"mode": "page", "title": "Done", "text": "", "start_again": True,
                                      "label": "Again"}})
    assert "Done" in client.get(address).text


def test_the_upkeep_forgets_old_sends(world):
    client, people, ids = world
    deploy(client, people, ids, flow())
    send(client)
    age(client)
    upkeep.tidy(client.app.state.database, None, form_sends.utcnow())
    with client.app.state.database.session() as db:
        assert db.scalars(select(FormSend)).all() == []


def test_a_run_s_first_form_ending_is_its_answer(world, make_client):
    """Task 1's ruling: a run's worker keeps the first answer of a form's run; a second Form ending passes on."""
    import time

    client, people, ids = world
    built = flow(mode="page", title="first {{ json.name }}")
    built["nodes"].append(node("e2", "formEnding", "Again", {"mode": "page", "title": "second"}, 400))
    built["edges"].append(edge("e", "e2"))
    deploy(client, people, ids, built)
    running = make_client(workers=1)
    address = send(running)
    deadline = time.monotonic() + 15
    while state(running, address) == "working" and time.monotonic() < deadline:
        time.sleep(0.1)
    page = running.get(address).text
    assert state(running, address) == "ending" and "first Ada" in page and "second" not in page


@pytest.mark.parametrize("planted", ['x; Domain=evil.example', "a" * 200, "bad value", ""])
def test_a_send_cookie_of_another_shape_is_replaced_not_sent_back(world, planted):
    """CodeQL review of 7./8. 12.: the browser's send secret came back from its own cookie as it was; one of another
    shape than Flowyard makes is replaced by a new one."""
    client, people, ids = world
    deploy(client, people, ids, flow())
    if planted:
        client.cookies.set("flowyard_form_send", planted)
    sent = client.post("/form/orders", data={"csrf_token": token(client, "/form/orders"), "name": "Ada"},
                       follow_redirects=False)
    cookie = [value for name, value in sent.headers.multi_items() if name == "set-cookie"
              and value.startswith("flowyard_form_send=")][0]
    secret = cookie.split(";", 1)[0].split("=", 1)[1]
    assert secret != planted and 32 <= len(secret) <= 64 and all(c.isalnum() or c in "-_" for c in secret)
