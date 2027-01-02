# SPDX-License-Identifier: AGPL-3.0-or-later
"""The test address of a webhook (spec 2026-11-29-flowyard-webhook-addresses-design.md; plan 18,
Task 1): one who may run the workflow listens; the next call of /webhook-test/{path} with the step's
method runs what was in the editor, once, as a run of the editor's content in UAT. No listener, an
expired one, a second call: 404; another method: 405."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from flowyard.models import Execution, WebhookTest, utcnow
from flowyard.runs import webhook_tests
from tests._engine import definition, edge, fields, node
from tests._world import API, set_role, sign_in

HOOKED = definition([node("w", "webhookTrigger", "Hook", {"path": "Hook/Test/", "method": "POST"}),
                     node("s", "set", "Note", fields(("noted", "{{ json.body.n }}")), 200)], [edge("w", "s")])


def listen(client, workflow_id, content=HOOKED, node_id="w"):
    return client.post(f"/api/v1/workflows/{workflow_id}/test-webhook", json={"node_id": node_id, "definition": content},
                       headers=API)


def runs_of(client, workflow_id):
    with client.app.state.database.session() as db:
        return db.scalars(select(Execution).where(Execution.workflow_id == workflow_id).order_by(Execution.id)).all()


def test_a_listener_runs_the_editor_s_content_once(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    answer = listen(client, ids["Invoices"])
    assert answer.status_code == 200 and "expires_at" in answer.json()
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/test-webhook", headers=API).json()["listening"] is True
    called = client.post("/webhook-test/hook/test", json={"n": 5})
    assert called.status_code == 202
    [run] = runs_of(client, ids["Invoices"])
    assert (run.environment, run.version_number, run.trigger_type, run.start_node_id, run.triggered_by) == \
        ("uat", None, "webhookTrigger", "w", people["mia"].id)
    assert run.definition == HOOKED and run.start_items[0]["json"]["body"] == {"n": 5}
    state = client.get(f"/api/v1/workflows/{ids['Invoices']}/test-webhook", headers=API).json()
    assert (state["listening"], state["execution_id"]) == (False, run.id)
    assert client.post("/webhook-test/hook/test", json={"n": 6}).status_code == 404  # once
    assert len(runs_of(client, ids["Invoices"])) == 1


def test_no_listener_another_method_or_an_expired_one_is_refused(world):
    client, people, ids = world
    assert client.post("/webhook-test/hook/test", json={}).status_code == 404
    sign_in(client, people["mia"])
    assert listen(client, ids["Invoices"]).status_code == 200
    assert client.get("/webhook-test/hook/test").status_code == 405
    with client.app.state.database.session() as db:
        for row in db.scalars(select(WebhookTest)):
            row.expires_at = utcnow() - timedelta(seconds=1)
    assert client.post("/webhook-test/hook/test", json={}).status_code == 404
    assert runs_of(client, ids["Invoices"]) == []


def test_one_path_one_listening_workflow(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    assert listen(client, ids["Invoices"]).status_code == 200
    refused = listen(client, ids["Notes"])
    assert refused.status_code == 422 and "Another workflow listens on this path now." in refused.text
    assert listen(client, ids["Invoices"]).status_code == 200  # its own again: a new listener
    with client.app.state.database.session() as db:
        assert len(db.scalars(select(WebhookTest)).all()) == 1


def test_a_reader_may_not_listen_and_stop_ends_it(world):
    client, people, ids = world
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    sign_in(client, people["otto"])
    assert listen(client, ids["Invoices"]).status_code == 403
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/test-webhook", headers=API).json()["listening"] is False
    sign_in(client, people["mia"])
    assert listen(client, ids["Invoices"]).status_code == 200
    assert client.delete(f"/api/v1/workflows/{ids['Invoices']}/test-webhook", headers=API).status_code == 204
    assert client.post("/webhook-test/hook/test", json={}).status_code == 404


def test_what_is_listened_with_is_checked(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    assert listen(client, ids["Invoices"], node_id="s").status_code == 422  # no Webhook step
    pathless = definition([node("w", "webhookTrigger", "Hook", {"path": "", "method": "POST"})], [])
    assert listen(client, ids["Invoices"], pathless).status_code == 422
    broken = definition([node("w", "webhookTrigger", "Hook", {"path": "x"}), node("w", "set", "Twice")], [])
    assert listen(client, ids["Invoices"], broken).status_code == 422


def test_old_listeners_go(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    listen(client, ids["Invoices"])
    with client.app.state.database.session() as db:
        assert webhook_tests.clear_expired(db, utcnow()) == 0
        assert webhook_tests.clear_expired(db, utcnow() + timedelta(minutes=3)) == 1


# -- the review of plan 18 ---------------------------------------------------------------------------------
def test_two_listens_at_once_end_in_one_listener_and_a_sentence(world, monkeypatch):
    """M4: the check of another workflow's listener and the new row are not one step; when another came
    meanwhile, the path's own constraint says so (422), and a second click of one's own is listening."""
    client, people, ids = world
    sign_in(client, people["mia"])
    assert listen(client, ids["Notes"]).status_code == 200
    monkeypatch.setattr(webhook_tests, "listening", lambda *args: None)  # the check came first
    refused = listen(client, ids["Invoices"])
    assert refused.status_code == 422 and "Another workflow listens on this path now." in refused.text
    assert listen(client, ids["Notes"]).status_code == 200  # its own again


def test_a_call_that_came_before_a_new_listen_runs_nothing(world):
    """SQLite gives the new row the id of the one it replaces: the content of before ran with what is pinned now (second review of plan 99)."""
    from types import SimpleNamespace

    import pytest

    from flowyard.runs.start import WorkflowGone
    from flowyard.web import outside

    client, people, ids = world
    sign_in(client, people["mia"])
    listen(client, ids["Invoices"])
    found = outside.find(client.app.state.database, "test", "webhook", "hook/test")
    listen(client, ids["Invoices"])
    with pytest.raises(WorkflowGone):
        outside.queue(SimpleNamespace(app=client.app), found, {"json": {}}, [])
    assert runs_of(client, ids["Invoices"]) == [] and client.post("/webhook-test/hook/test", json={"n": 5}).status_code == 202


def test_a_call_that_finds_nobody_takes_no_lock(world, monkeypatch):
    """M5: an unauthenticated call of /webhook-test/<anything> reads first; it locks only a listener."""
    client, _people, _ids = world
    locked = []
    monkeypatch.setattr(webhook_tests, "begin_writing", lambda db: locked.append(db))
    assert client.post("/webhook-test/nobody/here", json={}).status_code == 404
    assert locked == []
