# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run in UAT or in production (plan 28, Task 1; the owner, 30. 11.: a workflow saved only to production said
"The workflow needs a trigger"): production runs its saved version as a run in production, with the production
values of its credentials, only while production is on; the workflow's page offers what can run."""
from __future__ import annotations

import re
from typing import Any, ClassVar

import pytest

from flowyard import nodes, workflow_versions, workflows
from flowyard.credentials import service
from flowyard.projects import Invalid
from flowyard.roles import Forbidden
from flowyard.models import Execution, Workflow
from flowyard.nodes.base import NodeType
from flowyard.runs import service as runs
from tests._engine import definition, edge, node
from tests._world import API, build, set_role, sign_in
from tests.conftest import form_token
from tests.test_calls import run_now

SAVED_ONLY = "Production runs its saved version only."


class _Which(NodeType):
    """A step for the tests: says whose values its credential gave."""
    type = "testWhich"
    label = "Which"
    description = "Says whose values it got."
    group = "action"
    params: ClassVar[list[dict[str, Any]]] = []
    credential_slots: ClassVar[list[dict[str, Any]]] = [{"name": "auth", "label": "Auth", "types": ["bearer"]}]

    @classmethod
    def run_item(cls, ctx, index, item):
        return {"main": [{"json": {"which": ctx.credential("auth")["token"].split("-")[0]}}]}


@pytest.fixture
def world(client, monkeypatch):
    monkeypatch.setitem(nodes.REGISTRY, "testWhich", _Which)
    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        credential = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"],
                                    name="Token", type="bearer", production={"token": "prod-s3cret"},
                                    production_hosts="api.example.com", uat={"token": "uat-s3cret"},
                                    uat_hosts="api.example.com").id
    return client, people, ids, credential


def flow(credential, start="manualTrigger"):
    return definition([node("m", start, "Start", {"path": "orders"} if start == "webhookTrigger" else {}),
                       dict(node("w", "testWhich", "Which", {}, 200), credentials={"auth": credential})],
                      [edge("m", "w")])


def saved(client, people, workflow_id, content, target, base=1):
    with client.app.state.database.session() as db:
        return workflow_versions.save(db, people["mia"], workflow_id, target=target, base_version=base,
                                      definition=content)


def switched(client, people, workflow_id, **on):
    with client.app.state.database.session() as db:
        workflows.switch(db, people["mia"], workflow_id, **on)


def started(client, person, workflow_id, **values):
    with client.app.state.database.session() as db:
        return runs.start_by_hand(db, person, workflow_id, environment="production", **values).id


def test_production_runs_its_saved_version_with_production_values(world):
    client, people, ids, credential = world
    saved(client, people, ids["Invoices"], flow(credential), "production")
    switched(client, people, ids["Invoices"], production=True)
    run = started(client, people["mia"], ids["Invoices"])
    with client.app.state.database.session() as db:
        execution = db.get(Execution, run)
        number = db.get(Workflow, ids["Invoices"]).production_version.number
        assert (execution.environment, execution.version_number, execution.debug) == ("production", number, False)
    status, steps = run_now(client, run)
    which = steps["w"]
    assert status == "success" and which.outputs["main"][0]["json"] == {"which": "prod"}


def test_production_refuses_editor_content_a_step_and_off(world):
    client, people, ids, credential = world
    saved(client, people, ids["Invoices"], flow(credential), "production")
    for values in ({"definition": flow(credential)}, {"stop_at": "w"}, {"reuse_run": 1}, {"stop_before": True}):
        switched(client, people, ids["Invoices"], production=True)
        with pytest.raises(Invalid) as refused:
            started(client, people["mia"], ids["Invoices"], **values)
        assert [problem.message for problem in refused.value.problems] == [SAVED_ONLY], values
    switched(client, people, ids["Invoices"], production=False)
    with pytest.raises(Invalid) as refused:
        started(client, people["mia"], ids["Invoices"])
    assert [problem.message for problem in refused.value.problems] == ["Production is off: turn it on first."]


def test_production_needs_its_version(world):
    client, people, ids, credential = world
    saved(client, people, ids["Invoices"], flow(credential), "uat")
    with pytest.raises(Invalid) as refused:
        started(client, people["mia"], ids["Invoices"])
    assert [problem.message for problem in refused.value.problems] == ["Save it to production first."]


def test_a_runner_may_run_production_a_viewer_not(world):
    client, people, ids, credential = world
    saved(client, people, ids["Invoices"], flow(credential), "production")
    switched(client, people, ids["Invoices"], production=True)
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    assert started(client, people["otto"], ids["Invoices"])
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    with pytest.raises(Forbidden):
        started(client, people["otto"], ids["Invoices"])


def _choices(client, workflow_id):
    page = client.get(f"/workflows/{workflow_id}").text
    return (re.findall(r'name="environment" value="(uat|production)"', page), "data-run-menu" in page,
            "Runs when its production address is called" in page,
            f'href="/workflows/{workflow_id}/editor?listen=' in page)


def test_the_page_offers_what_can_run(world):
    client, people, ids, credential = world
    sign_in(client, people["mia"])
    workflow_id = ids["Invoices"]
    assert _choices(client, workflow_id) == (["uat"], False, False, False)  # nothing can run: Run says why
    saved(client, people, workflow_id, flow(credential), "production")
    assert _choices(client, workflow_id) == (["production"], False, False, False)  # the owner's case
    page = client.get(f"/workflows/{workflow_id}").text
    assert ">Run in production<" in re.sub(r"\s+", " ", re.sub(r"<svg.*?</svg>", "", page)).replace("> ", ">")
    saved(client, people, workflow_id, flow(credential), "uat", base=2)  # the same content: version 2 in both
    assert _choices(client, workflow_id) == (["uat", "production"], True, False, False)
    saved(client, people, workflow_id, flow(credential, "webhookTrigger"), "production", base=2)
    assert _choices(client, workflow_id) == (["uat"], False, True, False)  # production waits for its address
    saved(client, people, workflow_id, flow(credential, "webhookTrigger"), "uat", base=3)
    assert _choices(client, workflow_id) == ([], False, True, True)  # UAT listens in the editor, as before


def test_the_page_runs_the_environment_chosen(world):
    client, people, ids, credential = world
    saved(client, people, ids["Invoices"], flow(credential), "production")
    sign_in(client, people["mia"])
    page = f"/workflows/{ids['Invoices']}"
    answer = client.post(f"{page}/runs", data={"csrf_token": form_token(client, page), "environment": "production"})
    assert answer.status_code == 422 and "Production is off: turn it on first." in answer.text
    switched(client, people, ids["Invoices"], production=True)
    answer = client.post(f"{page}/runs", data={"csrf_token": form_token(client, page), "environment": "production"})
    assert answer.status_code == 303
    run_id = int(answer.headers["location"].split("/runs/")[1].split("?")[0])
    with client.app.state.database.session() as db:
        assert db.get(Execution, run_id).environment == "production"


def test_the_api_runs_production(world):
    client, people, ids, credential = world
    saved(client, people, ids["Invoices"], flow(credential), "production")
    switched(client, people, ids["Invoices"], production=True)
    sign_in(client, people["mia"])
    headers = API
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/runs", headers=headers, json={"environment": "production"})
    assert answer.status_code == 202
    with client.app.state.database.session() as db:
        assert db.get(Execution, answer.json()["id"]).environment == "production"
    refused = client.post(f"/api/v1/workflows/{ids['Invoices']}/runs", headers=headers,
                          json={"environment": "production", "definition": flow(credential)})
    assert refused.status_code == 422 and refused.json()["problems"][0]["message"] == SAVED_ONLY
    wrong = client.post(f"/api/v1/workflows/{ids['Invoices']}/runs", headers=headers, json={"environment": "test"})
    assert wrong.status_code == 422


def test_production_switched_or_saved_meanwhile_is_said(world, monkeypatch):
    """Review Focus 4: the switch and the version are read again under the workflow's lock (queue_run's while_on)."""
    from flowyard.runs import start

    client, people, ids, credential = world
    saved(client, people, ids["Invoices"], flow(credential), "production")
    switched(client, people, ids["Invoices"], production=True)
    monkeypatch.setattr(start, "_still_on", lambda *args: False)  # another version saved since it was read
    with pytest.raises(Invalid) as refused:
        started(client, people["mia"], ids["Invoices"])
    assert [problem.message for problem in refused.value.problems] == ["Production has another version since: run it again."]
    with client.app.state.database.session() as db:
        assert db.query(Execution).filter(Execution.environment == "production").count() == 0


def test_production_by_hand_only_for_a_start_that_is_run_so(world):
    """Review of plan 28 (declined to judge, ruled): a start that happens by itself (On error, When a workflow
    calls, Email received) never runs in production with a made-up item; Manual and Schedule do."""
    client, people, ids, credential = world
    saved(client, people, ids["Invoices"], flow(credential, "errorTrigger"), "production")
    switched(client, people, ids["Invoices"], production=True)
    with pytest.raises(Invalid) as refused:
        started(client, people["mia"], ids["Invoices"])
    assert [problem.message for problem in refused.value.problems] == ["In production this start runs only when it happens."]
    sign_in(client, people["mia"])
    assert _choices(client, ids["Invoices"])[0] == ["uat"]  # the empty UAT version: Run in UAT says why
    saved(client, people, ids["Invoices"], flow(credential, "scheduleTrigger"), "production", base=2)
    assert started(client, people["mia"], ids["Invoices"])


def test_every_single_run_button_names_its_environment(world):
    """Review of plan 28, minor 5: the listening Run says UAT too."""
    client, people, ids, credential = world
    saved(client, people, ids["Invoices"], flow(credential, "webhookTrigger"), "uat")
    sign_in(client, people["mia"])
    page = re.sub(r"<svg.*?</svg>", "", client.get(f"/workflows/{ids['Invoices']}").text)
    assert re.search(r'editor\?listen=m">\s*Run in UAT</a>', page)
