# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 70: Flowyard registers the webhooks of Jira: event steps in Jira itself and removes them. A reconcile (the
thread of runs/jira_hooks.py) compares what the switched-on environments want with what is registered: it registers
what is missing (Cloud: signed by the step's token), removes what is changed or gone, keeps a removal Jira refused
to try again, and marks a step whose credential may not register "set up by hand"."""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from sqlalchemy import select, update

from flowyard import workflow_versions, workflows
from flowyard.credentials import service
from flowyard.models import JiraWebhook, WorkflowVersion
from flowyard.runs import jira_hooks
from tests._engine import definition, edge, fields, node
from tests._world import build, sign_in
from tests.fake_jira import CLOUD, installed

ORIGIN = "https://flowyard.example.com"


@pytest.fixture
def world(client, monkeypatch):
    database, box = client.app.state.database, client.app.state.secret_box
    fake = installed(monkeypatch, "jira_cloud")
    people, ids = build(database)
    with database.session() as db:
        credential = service.create(db, people["mia"], box, project_id=ids["finance"], name="Jira", type="jira_cloud",
                                    production=CLOUD, uat_uses_production=True).id
    return App(client, database, box), people, ids, fake, credential


class App:
    """The test's app: its database and its box (the tokens and the credential the app reads)."""

    def __init__(self, client, database, box):
        self.client, self.database, self.box = client, database, box

    def session(self):
        return self.database.session()


def flow(credential, events="jira:issue_created", jql="project = ACME"):
    start = node("w", "jiraTrigger", "Jira", {"path": "jira-acme", "events": events, "jql": jql})
    if credential is not None:
        start["credentials"] = {"jira": credential}
    return definition([start, node("s", "set", "Set", fields(("x", "1")), 200)], [edge("w", "s")])


def deploy(app, people, ids, definition_, *, production=True, uat=False):
    with app.session() as db:
        for target in ("uat", "production"):
            newest = db.scalar(select(WorkflowVersion.number).where(WorkflowVersion.workflow_id == ids["Invoices"])
                               .order_by(WorkflowVersion.number.desc()).limit(1))
            workflow_versions.save(db, people["mia"], ids["Invoices"], target=target, base_version=newest,
                                   definition=definition_)
        workflows.switch(db, people["mia"], ids["Invoices"], uat=uat, production=production)


def reconcile(app):
    jira_hooks.reconcile(app.database, box=app.box, public_origin=ORIGIN)


def rows(app):
    with app.session() as db:
        return [(row.environment, row.state, row.jira_id, row.signed) for row in db.scalars(select(JiraWebhook))]


def test_switching_on_registers_one_webhook_with_the_step_s_events_and_address(world):
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    [(jira_id, body)] = fake.webhooks.items()
    assert body["events"] == ["jira:issue_created"]
    assert body["filters"] == {"issue-related-events-section": "project = ACME"}
    assert body["url"].startswith(f"{ORIGIN}/webhook/jira-acme?token=fy_wh_")
    token = body["url"].split("=")[1]
    assert body["secret"] and body["secret"] != token  # a secret of its own, never the address's token (review)
    assert rows(app) == [("production", "registered", jira_id, True)]
    reconcile(app)  # in step: nothing more (Review Focus 4)
    assert len(fake.webhooks) == 1 and fake.requests.count("POST /rest/webhooks/1.0/webhook") == 1


def test_switching_off_removes_it(world):
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    with app.session() as db:
        workflows.switch(db, people["mia"], ids["Invoices"], production=False)
    reconcile(app)
    assert fake.webhooks == {} and rows(app) == []


def test_a_changed_step_is_registered_anew(world):
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    first = set(fake.webhooks)
    deploy(app, people, ids, flow(credential, events="jira:issue_created, comment_created"))
    reconcile(app)  # the old one removed
    assert fake.webhooks == {}
    reconcile(app)  # the new one registered by the next pass (a row a step: review of plans 69-73)
    assert set(fake.webhooks).isdisjoint(first) and len(fake.webhooks) == 1
    assert next(iter(fake.webhooks.values()))["events"] == ["jira:issue_created", "comment_created"]


def test_jira_refusing_the_rights_leaves_it_to_set_up_by_hand(world):
    app, people, ids, fake, credential = world
    fake.refuse_webhooks = True
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    assert rows(app) == [("production", "manual", None, False)]
    with app.session() as db:
        assert db.scalar(select(JiraWebhook.problem))["values"]["detail"] == "You do not have permission."


def test_a_step_without_a_credential_is_set_up_by_hand(world):
    app, people, ids, fake, _credential = world
    deploy(app, people, ids, flow(None))
    reconcile(app)
    assert rows(app) == [("production", "manual", None, False)] and fake.webhooks == {}


def test_a_removal_jira_did_not_take_is_kept_and_tried_again(world):  # Review Focus 4
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    with app.session() as db:
        workflows.switch(db, people["mia"], ids["Invoices"], production=False)
    fake.down = True
    reconcile(app)
    assert [state for _environment, state, _id, _signed in rows(app)] == ["removing"]
    fake.down = False
    reconcile(app)
    assert fake.webhooks == {} and rows(app) == []


def test_a_workflow_in_the_trash_takes_its_webhook_with_it(world):
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    with app.session() as db:
        workflows.delete(db, people["mia"], ids["Invoices"])
    reconcile(app)
    assert fake.webhooks == {}


def _signed(body: bytes, secret: str) -> dict[str, str]:
    return {"X-Hub-Signature": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(),
            "Content-Type": "application/json"}


def test_signatures_are_required_once_jira_signed_a_call(world):  # Review Focus 3; review of plans 69-73, I4
    """Jira Cloud signs with the registration's own secret (not the address's token): until a signed call came the
    token alone lets one in (a Cloud that does not sign still works); after it, an unsigned call is refused, and a
    signature by the token is never one."""
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    [hook] = fake.webhooks.values()
    address, secret, token = hook["url"].replace(ORIGIN, ""), hook["secret"], hook["url"].split("=")[1]
    body = json.dumps({"webhookEvent": "jira:issue_created", "issue": {"key": "ACME-1"}}).encode()
    plain = {"Content-Type": "application/json"}
    first = app.client.post(address, content=body, headers=plain).status_code
    by_token = app.client.post(address, content=body, headers=_signed(body, token)).status_code
    signed = app.client.post(address, content=body, headers=_signed(body, secret)).status_code
    after = app.client.post(address, content=body, headers=plain).status_code
    assert (first, by_token, signed, after) == (202, 401, 202, 401)


def _states(client, ids, person):
    sign_in(client, person)
    answer = client.get(f"/api/v1/workflows/{ids['Invoices']}/jira-hooks/w", headers={"X-Flowyard": "1"})
    return answer.status_code, answer.json()


def test_the_step_s_window_reads_each_environment_s_state(world):
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    status, found = _states(app.client, ids, people["mia"])
    assert status == 200 and found["production"]["state"] == "waiting" and found["uat"]["state"] == "off"
    reconcile(app)
    _status, found = _states(app.client, ids, people["mia"])
    assert found["production"] == {"state": "registered", "problem": None}


def test_a_refusal_is_said_in_the_reader_s_words(world):
    app, people, ids, fake, credential = world
    fake.refuse_webhooks = True
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    _status, found = _states(app.client, ids, people["mia"])
    assert found["production"]["state"] == "manual"
    assert found["production"]["problem"] == "Jira answered 403: You do not have permission."


def test_somebody_who_does_not_see_the_workflow_gets_404(world):
    app, people, ids, _fake, credential = world
    deploy(app, people, ids, flow(credential))
    assert _states(app.client, ids, people["otto"])[0] == 404


def test_a_jira_on_an_internal_address_is_never_called(client, monkeypatch):  # review of plans 69-73, critical 1
    """The reconcile's calls go through the SSRF guard with the hosts the administrator allowed, as a run's do: a
    Data Center credential naming a loopback address gives no call to it."""
    database, box = client.app.state.database, client.app.state.secret_box
    fake = installed(monkeypatch, "jira_dc")
    people, ids = build(database)
    with database.session() as db:
        credential = service.create(db, people["mia"], box, project_id=ids["finance"], name="Inside", type="jira_dc",
                                    production={"address": "http://127.0.0.1:8460", "token": "a-token-of-the-inside"},
                                    uat_uses_production=True).id
    app = App(client, database, box)
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    assert fake.requests == [] and fake.webhooks == {}
    with app.session() as db:
        [row] = db.scalars(select(JiraWebhook)).all()
        assert row.jira_id is None and "loopback" in str(row.problem)



def test_a_registration_whose_answer_was_lost_is_never_made_twice(world):  # review of plans 69-73, I2
    app, people, ids, fake, credential = world
    fake.lose_created_answer = True  # Jira makes it, its answer is lost (a timeout)
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    assert len(fake.webhooks) == 1 and [state for _e, state, _i, _s in rows(app)] == ["pending"]
    fake.lose_created_answer = False
    reconcile(app)
    reconcile(app)
    [(jira_id, _body)] = fake.webhooks.items()
    assert rows(app) == [("production", "registered", jira_id, True)]


def test_an_empty_answer_to_a_registration_is_recorded_by_the_webhook_s_address(world):  # review, I2
    app, people, ids, fake, credential = world
    fake.empty_created = True
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    reconcile(app)
    [(jira_id, _body)] = fake.webhooks.items()
    assert rows(app) == [("production", "registered", jira_id, True)]


def test_a_step_another_server_holds_is_left_to_it(world):  # review, I2: two servers
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    with app.session() as db:
        first = jira_hooks._plan(db, app.box, ORIGIN)
        db.commit()
    with app.session() as db:
        second = jira_hooks._plan(db, app.box, ORIGIN)
        db.commit()
    assert len(first) == 1 and second == []
    for job in first:
        jira_hooks._record(app.database, job, jira_hooks._outcome(job, app.box, app.database))
    assert len(fake.webhooks) == 1 and [state for _e, state, _i, _s in rows(app)] == ["registered"]


def test_the_database_is_free_while_jira_is_called(world):  # review, I3 (SQLite's lock)
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    written = []
    handle = fake.handle

    def meanwhile(request):
        if request.method == "POST" and request.url.path.endswith("/rest/webhooks/1.0/webhook"):
            with app.session() as db:  # another writer while Jira answers: never "database is locked"
                db.execute(update(JiraWebhook).values(problem=None))
                db.commit()
                written.append(True)
        return handle(request)

    fake.handle = meanwhile
    import httpx
    from flowyard.nodes.services import jira_api
    jira_api.TRANSPORT = httpx.MockTransport(meanwhile)
    try:
        reconcile(app)
    finally:
        jira_api.TRANSPORT = fake.transport()
    assert written == [True] and len(fake.webhooks) == 1


def test_a_registration_jira_refuses_as_wrong_waits_for_the_step_to_change(world):  # review, minor 8
    app, people, ids, fake, credential = world
    fake.bad_webhook = True
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    reconcile(app)
    assert [state for _e, state, _i, _s in rows(app)] == ["refused"]
    assert fake.requests.count("POST /rest/webhooks/1.0/webhook") == 1
    fake.bad_webhook = False
    deploy(app, people, ids, flow(credential, jql="project = BETA"))
    reconcile(app)
    assert [state for _e, state, _i, _s in rows(app)] == ["registered"]


def test_a_step_without_events_is_never_sent_to_jira(world):  # review, minor 8
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential, events=""))
    reconcile(app)
    assert fake.requests == [] and [state for _e, state, _i, _s in rows(app)] == ["refused"]
    _status, found = _states(app.client, ids, people["mia"])
    assert found["production"]["problem"] == "Tick at least one event for Jira to call."


def test_a_removal_nobody_can_make_is_said_and_forgotten_by_an_editor(world):  # review, I5
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    [jira_id] = fake.webhooks
    with app.session() as db:
        workflows.switch(db, people["mia"], ids["Invoices"], production=False)
        service.delete(db, people["mia"], credential)  # nobody can read it to remove the webhook
        db.commit()
    reconcile(app)
    _status, found = _states(app.client, ids, people["mia"])
    assert found["production"]["state"] == "removing" and jira_id in found["production"]["problem"]
    assert fake.webhooks  # still in Jira: the window says so, not "Off"
    answer = app.client.post(f"/api/v1/workflows/{ids['Invoices']}/jira-hooks/w/forget", json={"environment": "production"},
                             headers={"X-Flowyard": "1"})
    assert answer.status_code == 200 and answer.json() == {"forgotten": True} and rows(app) == []


def test_the_window_says_when_the_version_switched_on_does_not_hold_the_step(world):  # review, minor 9
    app, people, ids, fake, credential = world
    deploy(app, people, ids, definition([node("m", "manualTrigger", "Start", {}), node("s", "set", "Set", fields(("x", "1")), 200)],
                                        [edge("m", "s")]))
    _status, found = _states(app.client, ids, people["mia"])
    assert found["production"]["state"] == "unsaved"


def test_stopping_waits_for_a_pass_that_runs(monkeypatch):  # review, I2: its outcomes recorded before the database goes
    import threading

    started, release = threading.Event(), threading.Event()

    def slow(*_args, **_kwargs):
        started.set()
        release.wait(5)

    monkeypatch.setattr(jira_hooks, "reconcile", slow)
    hooks = jira_hooks.JiraHooks(object(), box=None, public_origin=None, poll=0.01)
    hooks.start()
    assert started.wait(5)
    threading.Timer(0.3, release.set).start()
    hooks.stop()
    assert not hooks.thread.is_alive()
