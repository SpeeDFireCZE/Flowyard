# SPDX-License-Identifier: AGPL-3.0-or-later
"""A waiting run where others read a run's status (plan 35, Task 5): the scheduler wakes due requests, a webhook call
or a form's sender is not left hanging, the runs list, its Cancel, the API and insights."""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from flowyard.models import Execution, InsightsRollup, Workflow, utcnow
from flowyard.runs import approvals, queue, records, scheduler, service
from flowyard.web import form_pages, webhooks
from tests._world import build, sign_in
from tests.test_approval_pages import FLOW


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def _waiting(client, people, ids, **request):
    with client.app.state.database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="production",
                             trigger_type="manualTrigger", start_node_id="m", definition=FLOW, version_number=1,
                             triggered_by=people["mia"].id)
        run.status, run.started_at = "waiting", utcnow()
        approvals.open(db, run.id, "a", mode="link", approvers=[], comment_on=False, now=utcnow(),
                       valid_for=request.get("valid_for"), remind_after=None)
        return run.id


def test_the_scheduler_wakes_due_requests(world):
    client, people, ids = world
    run_id = _waiting(client, people, ids, valid_for=timedelta(hours=1))
    with client.app.state.database.session() as db:
        assert run_id not in scheduler.tick(db, utcnow())
    with client.app.state.database.session() as db:
        assert run_id in scheduler.tick(db, utcnow() + timedelta(hours=2))
        assert db.get(Execution, run_id).status == "queued"


@pytest.mark.parametrize("answer", [False, True])
def test_a_webhook_call_is_answered_when_its_run_pauses(world, answer):
    client, people, ids = world
    run_id = _waiting(client, people, ids)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(database=client.app.state.database)))
    response = asyncio.run(webhooks._wait_for_end(request, run_id, answer=answer))
    assert response.status_code == 202 and json.loads(response.body) == {"status": "waiting"}


def test_a_form_sender_sees_done_when_its_run_pauses(world):
    client, people, ids = world
    run_id = _waiting(client, people, ids)
    with client.app.state.database.session() as db:
        assert form_pages._state(db, run_id) == ("sent", None)


def test_the_runs_list_says_waiting_and_offers_cancel(world):
    client, people, ids = world
    run_id = _waiting(client, people, ids)
    sign_in(client, people["mia"])
    page = client.get(f"/workflows/{ids['Invoices']}/runs/{run_id}")
    assert page.status_code == 200 and "Waits for an answer at the step Approve." in page.text and 'class="run-cancel"' in page.text
    with client.app.state.database.session() as db:
        service.cancel(db, db.merge(people["mia"]), run_id)
    with client.app.state.database.session() as db:
        assert db.get(Execution, run_id).status == "canceled"


def test_insights_count_a_waiting_run_only_when_it_ends(world):
    client, people, ids = world
    run_id = _waiting(client, people, ids)
    with client.app.state.database.session() as db:
        assert db.scalar(select(InsightsRollup).where(InsightsRollup.workflow_id == ids["Invoices"])) is None
        queue.cancel(db, run_id, utcnow())
    with client.app.state.database.session() as db:
        assert db.scalar(select(InsightsRollup).where(InsightsRollup.workflow_id == ids["Invoices"])) is not None


def test_the_api_lists_waiting_runs(world):
    client, people, ids = world
    run_id = _waiting(client, people, ids)
    sign_in(client, people["mia"])
    found = client.get(f"/api/v1/workflows/{ids['Invoices']}/runs?status=waiting", headers={"X-Flowyard": "1"})
    assert found.status_code == 200 and [run["id"] for run in found.json()["items"]] == [run_id]
