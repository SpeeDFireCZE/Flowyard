# SPDX-License-Identifier: AGPL-3.0-or-later
"""Credentials in a run (spec 2026-11-29-flowyard-credentials-design.md; plan 21, Task 3): a step gets the
values of the run's environment, for the person the run acts for; what a run keeps never holds them."""
from __future__ import annotations

from typing import Any, ClassVar

import pytest
from sqlalchemy import select

from flowyard import nodes, workflow_versions
from flowyard.credentials import service, sharing
from flowyard.engine import StepFailed
from flowyard.models import Execution, ExecutionStep, Workflow
from flowyard.nodes.base import NodeType
from tests._engine import definition, edge, node
from tests._world import build, set_role
from tests.test_calls import grant, run_now, start


class _Use(NodeType):
    """A step for the tests: it gives its credential's values, or fails with them in its error."""
    type = "testUse"
    label = "Use"
    description = "Uses a credential."
    group = "action"
    params: ClassVar[list[dict[str, Any]]] = [{"name": "fail", "label": "Fail", "kind": "switch", "default": False}]
    credential_slots: ClassVar[list[dict[str, Any]]] = [{"name": "auth", "label": "Auth", "types": ["bearer"]}]

    @classmethod
    def run_item(cls, ctx, index, item):
        values = ctx.credential("auth")
        if ctx.param("fail", index):
            raise StepFailed("The request failed: {detail}", detail=f"refused {values['token']}")
        return {"main": [{"json": {"got": values}}]}


@pytest.fixture
def world(client, monkeypatch):
    monkeypatch.setitem(nodes.REGISTRY, "testUse", _Use)
    people, ids = build(client.app.state.database)
    return client, people, ids


def made(client, people, ids, **values):
    with client.app.state.database.session() as db:
        return service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="Token",
                              type="bearer", production={"token": "prod-s3cret"}, production_hosts="api.example.com",
                              **values).id


def using(credential_id, fail=False):
    return definition([node("m", "manualTrigger", "Start"),
                       dict(node("u", "testUse", "Use", {"fail": fail}, 200), credentials={"auth": credential_id})],
                      [edge("m", "u")])


def step_u(client, run_id):
    with client.app.state.database.session() as db:
        return db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == run_id, ExecutionStep.node_id == "u"))


def test_a_uat_run_takes_the_uat_values_and_keeps_none(world):
    client, people, ids = world
    credential = made(client, people, ids, uat={"token": "uat-s3cret"}, uat_hosts="api.example.com")
    run = start(client, people["mia"], ids["Invoices"], using(credential))
    status, _steps = run_now(client, run)
    kept = step_u(client, run)
    assert status == "success" and kept.outputs["main"][0]["json"]["got"] == {"token": "••••"}
    assert "s3cret" not in str(kept.outputs) + str(kept.input)


def test_a_uat_run_without_uat_values_fails_unless_the_exception_says_so(world):
    client, people, ids = world
    credential = made(client, people, ids)
    run = start(client, people["mia"], ids["Invoices"], using(credential))
    status, _steps = run_now(client, run)
    assert status == "error" and step_u(client, run).error["message"] == "“{name}” has no values for UAT."
    with client.app.state.database.session() as db:
        service.update(db, people["mia"], client.app.state.secret_box, credential, uat_uses_production=True)
    status, _steps = run_now(client, start(client, people["mia"], ids["Invoices"], using(credential)))
    assert status == "success"


def test_a_value_in_an_error_is_masked_too(world):
    client, people, ids = world
    credential = made(client, people, ids, uat_uses_production=True)
    run = start(client, people["mia"], ids["Invoices"], using(credential, fail=True))
    run_now(client, run)
    with client.app.state.database.session() as db:
        execution = db.get(Execution, run)
        assert "s3cret" not in str(execution.error_values) and "s3cret" not in str(step_u(client, run).error)
        assert step_u(client, run).error["values"]["detail"] == "refused ••••"


def test_a_run_uses_a_credential_only_for_one_who_may_use_it(world):
    client, people, ids = world
    credential = made(client, people, ids, uat_uses_production=True)
    grant(client, people, ids["Invoices"], "otto", "editor")  # he may change the workflow, not use the credential
    status, _steps = run_now(client, run := start(client, people["otto"], ids["Invoices"], using(credential)))
    assert status == "error" and step_u(client, run).error["message"] == "The credential is not there."
    with client.app.state.database.session() as db:
        sharing.share(db, people["mia"], credential, user_id=people["otto"].id, role="user")
    status, _steps = run_now(client, start(client, people["otto"], ids["Invoices"], using(credential)))
    assert status == "success"
    with client.app.state.database.session() as db:
        sharing.unshare(db, people["mia"], credential, next(row.id for row in sharing.members(db, people["mia"], credential) if row.user_id == people["otto"].id))
    status, _steps = run_now(client, run := start(client, people["otto"], ids["Invoices"], using(credential)))
    assert status == "error" and step_u(client, run).error["message"] == "The credential is not there."


def test_a_deleted_credential_is_not_there(world):
    client, people, ids = world
    credential = made(client, people, ids, uat_uses_production=True)
    with client.app.state.database.session() as db:
        service.delete(db, people["mia"], credential)
    status, _steps = run_now(client, run := start(client, people["mia"], ids["Invoices"], using(credential)))
    assert status == "error" and step_u(client, run).error["message"] == "The credential is not there."


def test_a_saved_version_s_run_acts_for_who_saved_it(world):
    """A runner runs the UAT version Mia saved: the credential is used for Mia, who may use it."""
    client, people, ids = world
    credential = made(client, people, ids, uat_uses_production=True)
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=using(credential))
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    status, _steps = run_now(client, start(client, people["otto"], ids["Invoices"], None))
    assert status == "success"


def test_a_runner_s_run_by_hand_takes_the_uat_version_never_content_sent(world):
    """The TODO of plan 19: a runner who may not edit ran whatever content the API was sent."""
    client, people, ids = world
    credential = made(client, people, ids, uat_uses_production=True)
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1,
                               definition=definition([node("m", "manualTrigger", "Start")], []))
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    run = start(client, people["otto"], ids["Invoices"], using(credential))
    with client.app.state.database.session() as db:
        execution = db.get(Execution, run)
        uat = db.get(Workflow, ids["Invoices"]).uat_version
        assert execution.definition == uat.definition and execution.version_number == uat.number


def test_a_runner_listening_runs_the_uat_version_for_who_saved_it(world):
    """The same for a test call: one who may not edit listens with the UAT version, and its run acts for
    the version's author."""
    from tests._world import API, sign_in

    client, people, ids = world
    credential = made(client, people, ids, uat_uses_production=True)
    hooked = definition([node("w", "webhookTrigger", "Hook", {"path": "cred/hook", "method": "POST"}),
                         dict(node("u", "testUse", "Use", {"fail": False}, 200), credentials={"auth": credential})],
                        [edge("w", "u")])
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=hooked)
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    sign_in(client, people["otto"])
    sent = definition([node("w", "webhookTrigger", "Hook", {"path": "cred/other", "method": "POST"})], [])
    assert client.post(f"/api/v1/workflows/{ids['Invoices']}/test-webhook", json={"node_id": "w", "definition": sent},
                       headers=API).status_code == 200
    assert client.post("/webhook-test/cred/hook", json={}).status_code == 202
    run = client.get(f"/api/v1/workflows/{ids['Invoices']}/test-webhook", headers=API).json()["execution_id"]
    status, _steps = run_now(client, run)
    with client.app.state.database.session() as db:
        assert db.get(Execution, run).version_number == 2
    assert status == "success"


# -- the review of plan 21 ---------------------------------------------------------------------------------
def test_the_answer_of_respond_to_webhook_and_the_items_of_a_called_run_are_masked(world, monkeypatch):
    from flowyard.credentials import runtime
    from flowyard.runs.start import queue_run

    client, people, ids = world
    credential = made(client, people, ids, uat_uses_production=True)
    hooked = definition([node("w", "webhookTrigger", "Hook", {"path": "mask/hook", "method": "POST", "respond": "respond_step"}),
                         dict(node("u", "testUse", "Use", {"fail": False}, 200), credentials={"auth": credential}),
                         node("r", "respondToWebhook", "Answer", {"code": 200, "body": "json",
                                                                  "json": {"t": "{{ json.got.token }}"}}, 400)],
                        [edge("w", "u"), edge("u", "r")])
    with client.app.state.database.session() as db:
        flow = db.get(Workflow, ids["Invoices"])
        run = queue_run(db, flow, environment="uat", start_node=hooked["nodes"][0], definition=hooked, version_number=None,
                        items=[{"json": {}}], triggered_by=people["mia"].id).id
    asked = []
    real = runtime.of_run
    monkeypatch.setattr(runtime, "of_run", lambda *args: asked.append(args[3]) or real(*args))
    status, _steps = run_now(client, run)
    with client.app.state.database.session() as db:
        assert status == "success" and db.get(Execution, run).response["body"] == {"t": "••••"}
    assert asked == [credential]
    many = using(credential)
    with client.app.state.database.session() as db:
        flow = db.get(Workflow, ids["Invoices"])
        run = queue_run(db, flow, environment="uat", start_node=many["nodes"][0], definition=many, version_number=None,
                        items=[{"json": {}}] * 3, triggered_by=people["mia"].id).id
    asked.clear()
    run_now(client, run)
    assert asked == [credential]  # one reading for the run, not one for each item


class _UseService(_Use):
    """The test step with a service's credential: it gives the hosts its values may go to."""
    type = "testUseService"
    credential_slots: ClassVar[list[dict[str, Any]]] = [{"name": "auth", "label": "Auth", "types": ["smb"]}]

    @classmethod
    def run_item(cls, ctx, index, item):
        return {"main": [{"json": {"hosts": ctx.credential("auth").hosts}}]}


def test_a_service_s_host_goes_to_the_run_as_written(world, monkeypatch):
    """Review of plan 22: a name with an underscore or an IPv6 address, which a list of hosts does not take."""
    client, people, ids = world
    monkeypatch.setitem(nodes.REGISTRY, "testUseService", _UseService)
    with client.app.state.database.session() as db:
        credential = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"],
                                    name="Files", type="smb", uat_uses_production=True,
                                    production={"host": "files_01.corp", "share": "docs", "user": "ada",
                                                "password": "pa55"}).id
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("u", "testUseService", "Use", {}, 200), credentials={"auth": credential})],
                      [edge("m", "u")])
    run = start(client, people["mia"], ids["Invoices"], flow)
    status, _steps = run_now(client, run)
    kept = step_u(client, run)
    assert status == "success", kept.error
    assert kept.outputs["main"][0]["json"]["hosts"] == ["files_01.corp"]


def test_mask_reaches_into_tuples_too():
    """Plan 60, Task 3: a header kept as a (name, value) pair showed its token in Try's trace."""
    from flowyard.credentials.runtime import MASK, mask

    assert mask({"headers": [("Authorization", "Bearer s3cret")]}, ["s3cret"]) == \
        {"headers": [["Authorization", f"Bearer {MASK}"]]}
