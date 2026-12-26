# SPDX-License-Identifier: AGPL-3.0-or-later
"""What Flowyard keeps beside a step, outside its definition: a webhook's tokens and a form's login (runs/step_keeps.py;
audit of 24. 12. 2026). It stays while anybody's unsaved draft holds the step, and two first writes at once are one."""
from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from flowyard import workflow_drafts, workflow_versions
from flowyard.models import FormLogin, WebhookToken, WorkflowVersion, utcnow
from flowyard.runs import form_logins, webhook_tokens
from tests._engine import definition, edge, fields, node
from tests._world import API, sign_in
from tests.test_form_sends import NAME


def _flow(value, *starts):
    return definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("x", value)), 200), *starts],
                      [edge("m", "s"), *(edge(one["id"], "s") for one in starts)])


def test_a_step_in_somebody_s_draft_keeps_its_token_and_password(world):
    """Mia's draft waited two days; a colleague's saves took them, and the form went to production without a password."""
    client, people, ids = world
    database, box, flow_id = client.app.state.database, client.app.state.secret_box, ids["Invoices"]
    mine = [node("f", "formTrigger", "Form", {"path": "orders", "auth": "password", "fields": [NAME]}, 0, 200),
            node("w", "webhookTrigger", "Hook", {"path": "orders", "auth": "token"}, 0, 400)]

    def save(value):
        with database.session() as db:
            newest = db.scalar(select(func.max(WorkflowVersion.number)).where(WorkflowVersion.workflow_id == flow_id))
            workflow_versions.save(db, people["owner"], flow_id, target="uat", base_version=newest, definition=_flow(value))
            return newest + 1

    number = save("1")
    with database.session() as db:
        workflow_drafts.put(db, people["mia"], flow_id, base_version=number, definition=_flow("1", *mine))
        for step in ("f", "gone"):
            form_logins.put(db, people["mia"], flow_id, step, "partners", "a-good-password-1", ip=None)
        kept = {step: webhook_tokens.ensure(db, box, people["mia"], flow_id, step) for step in ("w", "gone")}
        for model, column in ((FormLogin, "updated_at"), (WebhookToken, "created_at")):
            db.execute(update(model).values({column: utcnow() - timedelta(days=2)}))
    save("2")
    save("3")
    with database.session() as db:
        assert form_logins.get(db, people["mia"], flow_id, "f")["password_set"]
        assert webhook_tokens.tokens(db, box, people["mia"], flow_id, "w") == kept["w"]
        assert db.scalars(select(FormLogin.node_id)).all() == ["f"]  # a step nobody holds goes, as before
        assert webhook_tokens.tokens(db, box, people["mia"], flow_id, "gone") == {}


def _twice(ask):
    answers, barrier = [], threading.Barrier(2)

    def one():
        barrier.wait()
        answers.append(ask().status_code)

    threads = [threading.Thread(target=one) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    return answers


@pytest.mark.database
def test_two_first_writes_at_once_are_no_error(world):
    """A double click on Save of a form's password: the second was a 500, though the password was set."""
    client, people, ids = world
    sign_in(client, people["mia"])
    base = f"/api/v1/workflows/{ids['Invoices']}"
    for number in range(8):
        assert _twice(lambda: client.put(f"{base}/form-login/f{number}", headers=API,  # noqa: B023
                                         json={"username": "orders", "password": "a-good-password-1"})) == [200, 200]
        assert _twice(lambda: client.post(f"{base}/webhook-tokens/w{number}", headers=API,  # noqa: B023
                                          json={"environment": "uat"})) == [200, 200]
