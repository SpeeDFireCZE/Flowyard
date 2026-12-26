# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 70: Flowyard registers the webhooks of Jira: event steps in Jira itself and removes them. A reconcile (the
thread of runs/jira_hooks.py) compares what the switched-on environments want with what is registered: it registers
what is missing (Cloud: signed by the step's token), removes what is changed or gone, keeps a removal Jira refused
to try again, and marks a step whose credential may not register "set up by hand"."""
from __future__ import annotations

import json
import time

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from flowyard import workflow_versions, workflows
from flowyard.credentials import service
from flowyard.models import JiraWebhook, WorkflowVersion
from flowyard.runs import jira_hooks
from tests._engine import definition, edge, fields, node
from tests._world import build, sign_in
from tests.fake_jira import CLOUD, installed
from tests.fakes.http import transport
from tests.test_jira_event import signed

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
        return [(row.environment, row.state, row.jira_id, bool(row.signing_secret))
                for row in db.scalars(select(JiraWebhook))]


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
    reconcile(app)  # the old one removed, the new one registered at once: no half a minute without any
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
    by_token = app.client.post(address, content=body, headers=signed(body, token)).status_code
    by_secret = app.client.post(address, content=body, headers=signed(body, secret)).status_code
    after = app.client.post(address, content=body, headers=plain).status_code
    assert (first, by_token, by_secret, after) == (202, 401, 202, 401)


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
    (job,) = _planned(app)
    assert jira_hooks._claimed(app.database, job)
    reconcile(app)  # another server's pass
    assert fake.webhooks == {}
    _done(app, job)
    assert len(fake.webhooks) == 1 and [state for _e, state, _i, _s in rows(app)] == ["registered"]


def _planned(app):
    with app.session() as db:
        return jira_hooks._plan(db, app.box, ORIGIN)


def _done(app, job):
    jira_hooks._record(app.database, job, jira_hooks._outcome(job, app.box, app.database, ORIGIN))


# --- the audit of 24. 12. 2026 ---------------------------------------------------------------------------------------

def test_a_step_changed_while_another_server_registers_it_is_put_right(world):
    """The step stayed registered with its old events, the window said "registered", and nothing looked again."""
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential, events="jira:issue_created"))
    (job,) = _planned(app)
    assert jira_hooks._claimed(app.database, job)
    deploy(app, people, ids, flow(credential, events="comment_created"))
    reconcile(app)  # another server: the row is held
    _done(app, job)
    reconcile(app)
    assert [hook["events"] for hook in fake.webhooks.values()] == [["comment_created"]]
    assert [state for _e, state, _i, _s in rows(app)] == ["registered"]


def test_a_credential_that_names_another_jira_since_is_registered_there(world, monkeypatch):
    """Webhooks are numbered in each Jira alike: the number of ours was somebody else's in the new one, and went."""

    from flowyard.net import guard
    from flowyard.nodes.services import jira_api
    from tests.fake_jira import FakeJira

    app, people, ids, old, credential = world
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    [ours] = old.webhooks
    new = FakeJira("jira_cloud")
    theirs = {"name": "Payroll's own webhook", "url": "https://payroll.example.com/jira", "events": ["jira:issue_created"]}
    new.webhooks[ours], new.next = theirs, 20000
    both = {"acme.atlassian.net": old, "acme-new.atlassian.net": new}
    monkeypatch.setattr(jira_api, "TRANSPORT", transport(
        lambda request: both[request.headers["host"].split(":")[0]].handle(request)))
    monkeypatch.setattr(guard.GuardScope, "check_url", lambda *_args, **_kwargs: None)
    with app.session() as db:
        service.update(db, people["mia"], app.box, credential, production={"site": "https://acme-new.atlassian.net"})
    reconcile(app)
    assert len(new.webhooks) == 2 and new.webhooks[ours] == theirs
    _status, found = _states(app.client, ids, people["mia"])
    assert found["production"]["state"] == "registered" and "https://acme.atlassian.net" in found["production"]["problem"]
    deploy(app, people, ids, flow(credential, events="comment_created"))
    reconcile(app)
    assert new.webhooks[ours] == theirs and [one["events"] for number, one in new.webhooks.items() if number != ours] == \
        [["comment_created"]]


def test_a_copy_of_flowyard_at_another_address_leaves_the_webhook_of_the_first(world, caplog):
    """A backup restored on a second server took the first one's webhook out of Jira within a minute. After a change of
    FLOWYARD_PUBLIC_URL it stays too, and starts the workflow twice: said in the log, with no token."""
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    copy = "https://test-copy.example.com"
    for _pass in range(2):
        jira_hooks.reconcile(app.database, box=app.box, public_origin=copy)
    assert sorted(hook["url"].split("/webhook/")[0] for hook in fake.webhooks.values()) == [ORIGIN, copy]
    _status, found = _states(app.client, ids, people["mia"])
    assert found["production"]["state"] == "registered" and ORIGIN in found["production"]["problem"]
    [said] = [one.getMessage() for one in caplog.records if "stays in Jira" in one.getMessage()]
    assert f"{ORIGIN}/webhook/" in said and "token" not in said


def test_a_database_that_is_away_is_said_without_a_traceback(world, monkeypatch, caplog):
    app, *_rest = world
    database = app.database
    monkeypatch.setattr(database, "_sessions", lambda **_more: (_ for _ in ()).throw(
        OperationalError("SELECT 1", None, Exception("connection refused"))))
    hooks = jira_hooks.JiraHooks(database, app.box, ORIGIN, poll=0.05)
    hooks.start()
    time.sleep(0.5)
    hooks.stop()
    assert [(one.getMessage(), bool(one.exc_info)) for one in caplog.records if one.name.startswith("flowyard")] == [
        ("The database cannot be used now: connection refused", False)]


def test_a_refused_step_is_tried_again_once_its_credential_was_saved(world):
    """An API token of last year was replaced, and the step stayed "set up by hand" for good."""
    from tests.fake_jira import API_TOKEN

    app, people, ids, fake, credential = world
    with app.session() as db:
        service.update(db, people["mia"], app.box, credential, production={"api_token": "expired-token-of-last-year"})
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    asked = len(fake.requests)
    reconcile(app)
    assert [state for _e, state, _i, _s in rows(app)] == ["manual"] and len(fake.requests) == asked  # not each pass
    with app.session() as db:
        service.update(db, people["mia"], app.box, credential, production={"api_token": API_TOKEN})
    reconcile(app)
    assert [state for _e, state, _i, _s in rows(app)] == ["registered"] and len(fake.webhooks) == 1


def test_a_webhook_being_removed_still_wants_its_signature(world):
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    [hook] = fake.webhooks.values()
    address, body = hook["url"].replace(ORIGIN, ""), b'{"webhookEvent": "jira:issue_created"}'
    assert app.client.post(address, content=body, headers=signed(body, hook["secret"])).status_code == 202
    fake.down = True  # the step changes, and Jira does not take the removal
    deploy(app, people, ids, flow(credential, events="comment_created"))
    reconcile(app)
    assert [state for _e, state, _i, _s in rows(app)] == ["removing"]
    for headers in ({"Content-Type": "application/json"}, signed(body, "made-up")):
        assert app.client.post(address, content=body, headers=headers).status_code == 401
    assert app.client.post(address, content=body, headers=signed(body, hook["secret"])).status_code == 202


def test_a_webhook_of_before_the_audit_is_removed_only_when_it_is_flowyard_s(world):
    """Rows of 1.2.2 name no address: the webhook is looked up in Jira's list."""
    app, people, ids, fake, credential = world
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    [ours] = fake.webhooks
    with app.session() as db:
        db.execute(update(JiraWebhook).values(site=None, address=None))
        workflows.switch(db, people["mia"], ids["Invoices"], production=False)
    fake.webhooks[ours]["url"] = "https://payroll.example.com/jira"
    reconcile(app)
    assert list(fake.webhooks) == [ours] and rows(app) == []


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
    from flowyard.nodes.services import jira_api
    jira_api.TRANSPORT = transport(meanwhile)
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


@pytest.mark.parametrize("status", [408, 429])
def test_a_registration_jira_has_no_time_for_is_tried_again(world, status):
    """Many are made at once after an update: Jira's 429 counted as "it is wrong", and the step waited for a save."""
    app, people, ids, fake, credential = world
    fake.bad_webhook, fake.bad_webhook_status = True, status
    deploy(app, people, ids, flow(credential))
    reconcile(app)
    assert [state for _e, state, _i, _s in rows(app)] == ["pending"]
    fake.bad_webhook = False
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
