# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Webhook start that requires a token (plan 28, Task 3; the owner, 30. 11.: turned on at the step, which shows
its tokens): Flowyard makes a production and a UAT token a step, kept
encrypted outside the definition, shown to the workflow's editors; a call without the right one gets 401."""
from __future__ import annotations

import logging

import pytest
from sqlalchemy import delete, select

from flowyard import workflows
from flowyard.models import AuditEvent, Execution, WebhookToken, Workflow
from flowyard.roles import Forbidden
from flowyard.runs import webhook_tests, webhook_tokens
from tests._engine import definition, edge, fields, node
from tests._world import API, set_role, sign_in
from tests.test_webhooks import deploy, runs

GUARDED = definition([node("w", "webhookTrigger", "Hook", {"path": "orders/new", "method": "POST",
                                                           "respond": "immediately", "auth": "token"}),
                      node("s", "set", "Set", fields(("seen", "1")), 200)], [edge("w", "s")])


def made(client, people, ids, person="mia"):
    """The step's tokens, made as the editor's panel makes them."""
    with client.app.state.database.session() as db:
        return {environment: webhook_tokens.renew(db, client.app.state.secret_box, people[person], ids["Invoices"],
                                                   "w", environment)
                for environment in ("production", "uat")}


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_a_webhook_without_the_switch_stays_open(world):
    client, people, ids = world
    deploy(client, people, ids)
    assert client.post("/webhook/orders/new", json={}).status_code == 202


def test_the_right_token_runs_and_another_is_401(world):
    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    tokens = made(client, people, ids)
    assert tokens["production"].startswith("fy_wh_") and tokens["production"] != tokens["uat"]
    for address, right, wrong in (("/webhook", "production", "uat"), ("/webhook-uat", "uat", "production")):
        for headers in ({}, bearer(tokens[wrong]), bearer(""), {"Authorization": f"Basic {tokens[right]}"}):
            answer = client.post(f"{address}/orders/new", json={}, headers=headers)
            assert (answer.status_code, answer.json(), answer.headers.get("www-authenticate")) == \
                (401, {"error": "unauthorized"}, "Bearer"), (address, headers)
        assert client.post(f"{address}/orders/new", json={}, headers=bearer(tokens[right])).status_code == 202
    assert [run.environment for run in runs(client)] == ["production", "uat"]


def test_none_made_yet_is_401(world):
    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    assert client.post("/webhook/orders/new", json={}, headers=bearer("fy_wh_guess")).status_code == 401
    assert client.post("/webhook/orders/new", json={}).status_code == 401
    assert runs(client) == []


def test_a_renewed_token_replaces_the_old(world):
    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    old = made(client, people, ids)["production"]
    new = made(client, people, ids)["production"]
    assert new != old
    assert client.post("/webhook/orders/new", json={}, headers=bearer(old)).status_code == 401
    assert client.post("/webhook/orders/new", json={}, headers=bearer(new)).status_code == 202


def test_a_refused_test_call_keeps_listening(world):
    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    tokens = made(client, people, ids)
    with client.app.state.database.session() as db:
        webhook_tests.listen(db, people["mia"], ids["Invoices"], node_id="w", definition=GUARDED)
    assert client.post("/webhook-test/orders/new", json={}, headers=bearer(tokens["production"])).status_code == 401
    assert client.post("/webhook-test/orders/new", json={}).status_code == 401
    assert client.post("/webhook-test/orders/new", json={}, headers=bearer(tokens["uat"])).status_code in (200, 202)
    assert [run.environment for run in runs(client)] == ["uat"]


def test_the_scheme_in_any_case_and_spaces(world):
    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    token = made(client, people, ids)["production"]
    for header in (f"bearer {token}", f"BEARER   {token}  ", f"Bearer\t{token}"):
        assert client.post("/webhook/orders/new", json={}, headers={"Authorization": header}).status_code == 202, header
    for header in (f"Bearer{token}", f"Bearer {token}x", f"Bearer {token[:-1]}", token):
        assert client.post("/webhook/orders/new", json={}, headers={"Authorization": header}).status_code == 401, header


def test_only_an_editor_sees_or_renews_them(world):
    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    tokens = made(client, people, ids)
    sign_in(client, people["mia"])
    shown = client.get(f"/api/v1/workflows/{ids['Invoices']}/webhook-tokens/w", headers=API)
    assert shown.status_code == 200 and shown.json() == {"tokens": tokens}
    renewed = client.post(f"/api/v1/workflows/{ids['Invoices']}/webhook-tokens/w", headers=API,
                          json={"environment": "uat"})
    assert renewed.status_code == 200 and renewed.json()["token"] not in tokens.values()
    assert client.post(f"/api/v1/workflows/{ids['Invoices']}/webhook-tokens/w", headers=API,
                       json={"environment": "test"}).status_code == 422
    for role in ("viewer", "runner"):
        set_role(client.app.state.database, ids["finance"], people["otto"], role)
        sign_in(client, people["otto"])
        assert client.get(f"/api/v1/workflows/{ids['Invoices']}/webhook-tokens/w", headers=API).status_code == 403
        assert client.post(f"/api/v1/workflows/{ids['Invoices']}/webhook-tokens/w", headers=API,
                           json={"environment": "uat"}).status_code == 403
    with client.app.state.database.session() as db, pytest.raises(Forbidden):
        webhook_tokens.tokens(db, client.app.state.secret_box, people["otto"], ids["Invoices"], "w")


def test_the_token_is_never_logged_stored_plain_or_in_the_run(world, caplog):
    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    caplog.set_level(logging.DEBUG)
    token = made(client, people, ids)["production"]
    client.post("/webhook/orders/new", json={}, headers=bearer(token))
    client.post("/webhook/orders/new", json={}, headers=bearer(token + "x"))
    with client.app.state.database.session() as db:
        kept = [row.token_encrypted for row in db.scalars(select(WebhookToken))]
        events = db.scalars(select(AuditEvent)).all()
        audited = [str(row.details) for row in events]
        items = [str(run.start_items) for run in db.scalars(select(Execution))]
    assert kept and all(token not in one for one in kept)
    assert all(token not in one for one in audited + items) and token not in caplog.text
    assert [row.details for row in events if row.action == "webhook_token.renewed"] == \
        [{"step": "w", "environment": "production"}, {"step": "w", "environment": "uat"}]


def test_a_copy_of_the_workflow_has_no_tokens(world):
    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    made(client, people, ids)
    with client.app.state.database.session() as db:
        copy = workflows.duplicate(db, people["mia"], ids["Invoices"]).id
        assert webhook_tokens.tokens(db, client.app.state.secret_box, people["mia"], copy, "w") == {}


def test_missing_tokens_are_made_once_whoever_asks_at_once(world, monkeypatch):
    """Review of plan 28, I4: two windows (or two editors) making a step's missing tokens at once keep one pair, and
    each is told the pair kept; a row made meanwhile by another is no error."""
    from flowyard.runs import webhook_tokens as module

    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    box = client.app.state.secret_box
    with client.app.state.database.session() as db:
        first = webhook_tokens.ensure(db, box, people["mia"], ids["Invoices"], "w")
    with client.app.state.database.session() as db:
        again = webhook_tokens.ensure(db, box, people["mia"], ids["Invoices"], "w")
    assert first == again and set(first) == {"production", "uat"}
    real_rows = module._rows
    calls = []

    def stale(db, workflow_id, node_id):  # as another request read the rows before this one made them
        calls.append(1)
        return [] if len(calls) == 1 else real_rows(db, workflow_id, node_id)

    monkeypatch.setattr(module, "_rows", stale)
    with client.app.state.database.session() as db:
        assert webhook_tokens.ensure(db, box, people["mia"], ids["Invoices"], "w") == first
    sign_in(client, people["mia"])
    answer = client.put(f"/api/v1/workflows/{ids['Invoices']}/webhook-tokens/w", headers=API, json={})
    assert answer.status_code == 200 and answer.json() == {"tokens": first}


def test_a_renewed_token_is_dated_anew_and_a_workflow_s_tokens_are_capped(world, monkeypatch):
    from flowyard.runs import webhook_tokens as module

    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    made(client, people, ids)
    with client.app.state.database.session() as db:
        before = db.scalar(select(WebhookToken.created_at).where(WebhookToken.environment == "production"))
    made(client, people, ids)
    with client.app.state.database.session() as db:
        assert db.scalar(select(WebhookToken.created_at).where(WebhookToken.environment == "production")) >= before
    monkeypatch.setattr(module, "MAX_TOKENS", 2)  # a workflow's steps × two environments
    with client.app.state.database.session() as db, pytest.raises(webhook_tokens.Invalid) as refused:
        webhook_tokens.ensure(db, client.app.state.secret_box, people["mia"], ids["Invoices"], "other-step")
    assert refused.value.problems[0].message == "This workflow has too many tokens."


def test_a_workflow_deleted_for_good_takes_its_tokens(world):
    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    made(client, people, ids)
    with client.app.state.database.session() as db:
        db.execute(delete(Workflow).where(Workflow.id == ids["Invoices"]))
    with client.app.state.database.session() as db:
        assert db.scalars(select(WebhookToken)).all() == []


def test_a_refused_call_is_logged_quietly(world, caplog):
    """Review of plan 28, minor 3: callers without the token never fill the log an admin reads."""
    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    caplog.set_level(logging.INFO)
    for _ in range(3):
        client.post("/webhook/orders/new", json={})
    assert "without its token" not in caplog.text


def test_the_tokens_of_a_step_removed_go_once_no_version_in_uat_or_production_holds_it(world):
    """TODO: they stayed until the workflow was deleted. A save removes the tokens of steps that neither the version
    in UAT nor the one in production holds, made before the version the editor started from (a step being added and
    tried meanwhile keeps its own)."""
    from datetime import timedelta

    from flowyard import workflow_versions
    from flowyard.models import WorkflowVersion

    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    made(client, people, ids)
    database = client.app.state.database
    with database.session() as db:  # the tokens are older than the versions saved from here on, and than a day
        for row in db.scalars(select(WebhookToken)):
            row.created_at -= timedelta(days=2)
    without = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("seen", "1")), 200)],
                         [edge("m", "s")])

    def save(target, flow):
        with database.session() as db:
            newest = db.scalar(select(WorkflowVersion.number).where(WorkflowVersion.workflow_id == ids["Invoices"])
                               .order_by(WorkflowVersion.number.desc()).limit(1))
            workflow_versions.save(db, people["mia"], ids["Invoices"], target=target, base_version=newest,
                                   definition=flow)

    def kept():
        with database.session() as db:
            return sorted(row.environment for row in db.scalars(select(WebhookToken)))

    save("uat", without)  # production still holds the step: its tokens stay
    assert kept() == ["production", "uat"]
    save("production", without)
    assert kept() == []
    with database.session() as db:
        assert db.scalars(select(AuditEvent.details).where(AuditEvent.action == "webhook_token.removed")).all() == \
            [{"steps": ["w"]}]
    made(client, people, ids)  # a step being added in the editor and tried: newer than the version it starts from
    save("uat", without)
    assert kept() == ["production", "uat"]


def test_the_token_of_a_workflow_deleted_meanwhile_is_refused_once(world, monkeypatch):
    """The insert failed for the workflow that was gone, and token_for asked itself again without end."""
    from flowyard.projects import NotFound

    client, _people, ids = world
    asked = []
    row_of = webhook_tokens._row
    monkeypatch.setattr(webhook_tokens, "_row", lambda *given: asked.append(given) or row_of(*given))
    monkeypatch.setattr(webhook_tokens, "added", lambda _db, _row: False)
    with client.app.state.database.session() as db, pytest.raises(NotFound):
        webhook_tokens.token_for(db, client.app.state.secret_box, ids["Invoices"], "w", "uat")
    assert len(asked) == 2
