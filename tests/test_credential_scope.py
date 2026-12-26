# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keys of projects and workflows and the checkbox "For the whole project" (spec
2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 1): a credential of one workflow is offered and used
only there; old credentials stay for the whole project."""
from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from flowyard import projects, trash, workflows
from flowyard.credentials import runtime, service
from flowyard.engine import StepFailed
from flowyard.models import AuditEvent, Credential, Project, Workflow
from flowyard.secrets import keys
from tests._world import build, sign_in


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        ids["Payments"] = workflows.create(db, people["mia"], name="Payments", project_id=ids["finance"]).id
    return client, people, ids


def made(client, people, ids, **scope):
    with client.app.state.database.session() as db:
        return service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"],
                              name=scope.pop("name", "Token"), type="bearer", production={"token": "s3cret-tok"},
                              production_hosts="api.example.com", **scope).id


def test_projects_and_workflows_get_keys_of_their_own(world):
    client, _people, ids = world
    with client.app.state.database.session() as db:
        project, workflow = db.get(Project, ids["finance"]), db.get(Workflow, ids["Invoices"])
        first = keys.key_of(db, project)
        assert re.fullmatch(r"fy-pr-[a-z0-9]{10}", first) and keys.key_of(db, project) == first
        assert re.fullmatch(r"fy-wf-[a-z0-9]{10}", keys.key_of(db, workflow))
        assert keys.key_of(db, workflow) != keys.key_of(db, db.get(Workflow, ids["Payments"]))


def test_a_credential_of_one_workflow_is_used_and_offered_only_there(world):
    client, people, ids = world
    whole = made(client, people, ids, name="Whole")
    one = made(client, people, ids, name="Only invoices", for_whole_project=False, workflow_id=ids["Invoices"])
    box = client.app.state.secret_box
    with client.app.state.database.session() as db:
        assert db.get(Credential, whole).workflow_id is None and db.get(Credential, one).workflow_id == ids["Invoices"]
        assert runtime.reader(db, box, people["mia"], "production", one, ids["Invoices"])()["token"] == "s3cret-tok"
        with pytest.raises(StepFailed) as refused:
            runtime.reader(db, box, people["mia"], "production", one, ids["Payments"])()
        assert refused.value.message == "“{name}” is not for this workflow."
        assert runtime.reader(db, box, people["mia"], "production", whole, ids["Payments"])()["token"]
    sign_in(client, people["mia"])
    offered = lambda workflow: sorted(one["name"] for one in client.get(  # noqa: E731
        f"/api/v1/workflows/{workflow}/credentials?types=bearer").json()["choices"])
    assert offered(ids["Invoices"]) == ["Only invoices", "Whole"] and offered(ids["Payments"]) == ["Whole"]


def test_a_workflow_is_chosen_from_the_project_and_by_one_who_may_edit_it(world):
    client, people, ids = world
    with client.app.state.database.session() as db, pytest.raises(projects.Invalid) as missing:
        service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="X",
                       type="bearer", production={"token": "t"}, production_hosts="api.example.com", for_whole_project=False)
    assert [(one.field, one.message) for one in missing.value.problems] == [
        ("workflow", "Choose its workflow, or tick For the whole project.")]
    with client.app.state.database.session() as db, pytest.raises(projects.Invalid) as elsewhere:
        service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="X",
                       type="bearer", production={"token": "t"}, production_hosts="api.example.com", for_whole_project=False, workflow_id=ids["Notes"])
    assert [(one.field, one.message) for one in elsewhere.value.problems] == [
        ("workflow", "Choose a workflow of its project that you may edit.")]
    one = made(client, people, ids, for_whole_project=False, workflow_id=ids["Invoices"])
    with client.app.state.database.session() as db:
        service.update(db, people["mia"], client.app.state.secret_box, one, for_whole_project=True)
        assert db.get(Credential, one).workflow_id is None
        service.update(db, people["mia"], client.app.state.secret_box, one, for_whole_project=False,
                       workflow_id=ids["Payments"])
        assert db.get(Credential, one).workflow_id == ids["Payments"]
    whole = made(client, people, ids, name="Bank")
    with client.app.state.database.session() as db:  # "saved", and the whole project went on using it
        with pytest.raises(projects.Invalid) as missing:
            service.update(db, people["mia"], client.app.state.secret_box, whole, for_whole_project=False)
        assert [(one.field, one.message) for one in missing.value.problems] == [
            ("workflow", "Choose its workflow, or tick For the whole project.")]


def test_a_workflow_purged_from_the_trash_takes_its_credentials_along(world):
    """Review Focus 1: never widened to the whole project."""
    client, people, ids = world
    one = made(client, people, ids, for_whole_project=False, workflow_id=ids["Payments"])
    with client.app.state.database.session() as db:
        workflows.delete(db, people["mia"], ids["Payments"])
    with client.app.state.database.session() as db:
        trash.purge(db, people["owner"], "workflow", ids["Payments"])
    with client.app.state.database.session() as db:
        assert db.get(Credential, one) is None
        assert db.scalar(select(AuditEvent.action).where(AuditEvent.target_type == "credential",
                                                         AuditEvent.target_id == str(one),
                                                         AuditEvent.action == "credential.deleted"))


def test_the_forms_tick_nothing_by_default_and_take_the_workflow_of_the_step(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    page = client.get(f"/credentials?workflow={ids['Payments']}").text
    assert re.search(r'<input type="checkbox" name="whole_project"(?! checked)[^>]*>', page)
    assert re.search(rf'<option value="{ids["Payments"]}" data-project="{ids["finance"]}" selected', page)
    assert re.search(rf'<option value="{ids["finance"]}" selected', page)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    answer = client.post("/credentials", data={"csrf_token": token, "project": str(ids["finance"]), "name": "Nowhere",
                                               "type": "bearer", "production_hosts": "api.example.com", "production_token": "t"})
    assert answer.status_code == 422 and "Choose its workflow, or tick For the whole project." in answer.text
    answer = client.post("/credentials", data={"csrf_token": token, "project": str(ids["finance"]), "name": "Pay",
                                               "type": "bearer", "production_hosts": "api.example.com", "production_token": "t",
                                               "workflow": str(ids["Payments"])}, follow_redirects=False)
    shown = client.get(answer.headers["location"]).text
    assert answer.status_code == 303 and "Only for the workflow Payments" in shown
    workflow_page = client.get(f"/workflows/{ids['Payments']}").text
    project_page = client.get(f"/projects/{ids['finance']}").text
    assert re.search(r"fy-wf-[a-z0-9]{10}", workflow_page) and re.search(r"fy-pr-[a-z0-9]{10}", project_page)
    assert "data-copy" in workflow_page
