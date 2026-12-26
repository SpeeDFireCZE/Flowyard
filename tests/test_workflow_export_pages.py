# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 58, Task 2: a workflow exported (GET /api/v1/workflows/{id}/export) and imported (POST
/api/v1/workflows/import, and the page's dialog), anonymized, into UAT only."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from flowyard import workflow_versions
from flowyard.models import AuditEvent, Workflow
from tests._engine import definition, edge, node
from tests._world import API, build, set_role, sign_in

FLOW = definition([node("w", "webhookTrigger", "Hook", {"path": "orders/in", "method": "POST"}),
                   node("h", "httpRequest", "Call", {"method": "GET", "url": "https://intranet.example.com/x"})],
                  [edge("w", "h")])


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        version, _workflow = workflow_versions.latest(db, people["mia"], ids["Invoices"])
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=version.number,
                               definition=FLOW)
    return people, ids


def _export(client, workflow_id, structure_only="true"):
    return client.get(f"/api/v1/workflows/{workflow_id}/export?structure_only={structure_only}", headers=API)


def test_an_export_is_a_file_without_anything_internal(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    answer = _export(client, ids["Invoices"])
    assert answer.status_code == 200 and answer.headers["content-disposition"].startswith("attachment;")
    assert ".flowyard-workflow.json" in answer.headers["content-disposition"]
    found = answer.json()
    assert found["kind"] == "flowyard-workflow" and found["name"] == "Invoices" and found["structure_only"] is True
    assert all(step["params"] == {} for step in found["definition"]["nodes"])
    full = _export(client, ids["Invoices"], "false").json()
    assert "intranet.example.com" not in json.dumps(full) and "orders/in" not in json.dumps(full)
    with client.app.state.database.session() as db:
        said = [event.details for event in db.scalars(select(AuditEvent).where(AuditEvent.action == "workflow.exported"))]
    assert said == [{"structure_only": True}, {"structure_only": False}]


def test_an_import_says_which_step_does_not_fit(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    file = _export(client, ids["Invoices"], "false").json()
    file["definition"]["nodes"][0]["params"]["auth"] = "magic"
    answer = client.post("/api/v1/workflows/import", json={"project_id": ids["finance"], "file": file}, headers=API)
    assert answer.status_code == 422
    assert [one["message"] for one in answer.json()["problems"]] == ["Step “Hook”: Caller proves itself: This value does not fit here."]


def test_an_import_makes_a_workflow_in_uat_and_the_reader_of_the_project_may_not(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    file = _export(client, ids["Invoices"], "false").json()
    made = client.post("/api/v1/workflows/import", json={"project_id": ids["finance"], "file": file}, headers=API)
    assert made.status_code == 201, made.text
    with client.app.state.database.session() as db:
        workflow = db.get(Workflow, made.json()["id"])
        assert (workflow.name, workflow.project_id, workflow.production_version_id) == ("Invoices", ids["finance"], None)
        assert [one["id"] for one in workflow.uat_version.definition["nodes"]] == ["w", "h"]
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    sign_in(client, people["otto"])
    refused = client.post("/api/v1/workflows/import", json={"project_id": ids["finance"], "file": file}, headers=API)
    assert refused.status_code == 403


def test_what_is_no_workflow_file_is_refused_and_nothing_is_made(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    with client.app.state.database.session() as db:
        before = db.scalar(select(Workflow.id).order_by(Workflow.id.desc()))
    for file in ({"kind": "something"}, {"kind": "flowyard-workflow", "format": 1, "name": "X",
                                         "definition": {"nodes": [{"id": "z", "name": "Z", "type": "nope"}], "edges": []}}):
        refused = client.post("/api/v1/workflows/import", json={"project_id": ids["finance"], "file": file}, headers=API)
        assert refused.status_code == 422 and refused.json()["problems"]
    with client.app.state.database.session() as db:
        assert db.scalar(select(Workflow.id).order_by(Workflow.id.desc())) == before


def test_a_stranger_cannot_export(client, world):
    people, ids = world
    sign_in(client, people["otto"])
    assert _export(client, ids["Invoices"]).status_code == 404


# The pages: the workflow's Export dialog and download, the overview's and a project's Import dialog.

def _page_token(client, path):
    from tests.conftest import form_token

    return form_token(client, path)


def test_the_workflow_page_offers_the_export_and_downloads_it(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    page = client.get(f"/workflows/{ids['Invoices']}").text
    assert f'action="/workflows/{ids["Invoices"]}/export"' in page and 'name="structure_only" value="1" checked' in page
    answer = client.get(f"/workflows/{ids['Invoices']}/export?structure_only=0")
    assert answer.status_code == 200 and "attachment;" in answer.headers["content-disposition"]
    assert answer.json()["structure_only"] is False


def test_the_overview_imports_a_file_and_opens_the_editor(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    page = client.get("/").text
    assert 'action="/workflows/import"' in page and 'enctype="multipart/form-data"' in page
    file = _export(client, ids["Invoices"]).content
    made = client.post("/workflows/import", data={"csrf_token": _page_token(client, "/"), "project_id": str(ids["finance"]),
                                                  "next": "/"}, files={"file": ("x.flowyard-workflow.json", file)},
                       follow_redirects=False)
    assert made.status_code == 303 and made.headers["location"].endswith("/editor")
    with client.app.state.database.session() as db:
        said = [event.details for event in db.scalars(select(AuditEvent).where(AuditEvent.action == "workflow.imported"))]
    assert said == [{"name": "Invoices"}]


@pytest.mark.parametrize("content", [b"not json", b'{"kind": "else"}', b"x" * (2 * 1024 * 1024 + 1)])
def test_a_wrong_file_is_said_in_the_open_dialog(client, world, content):
    people, ids = world
    sign_in(client, people["mia"])
    refused = client.post("/workflows/import", data={"csrf_token": _page_token(client, "/"),
                                                     "project_id": str(ids["finance"]), "next": "/"},
                          files={"file": ("x.json", content)})
    assert refused.status_code in (413, 422)
    if refused.status_code == 422:
        import re

        assert re.search(r'<dialog class="[^"]*is-open[^"]*" id="import"', refused.text)
        assert "This is no workflow file of Flowyard." in refused.text


def test_export_links_are_never_prepared_ahead():
    from tests.test_instant_pages import _chosen
    from flowyard.web import speculation

    assert not _chosen(speculation.RULES["prerender"][0], "/workflows/7/export")


def test_an_import_asks_for_the_workflow_s_name(client, world):
    """The owner, 7. 12.: the import asks for the name at once, the file's name offered (app.js fills it in when a
    file is chosen); left empty, the file's name."""
    from flowyard.models import Workflow

    people, ids = world
    sign_in(client, people["mia"])
    page = client.get("/").text
    assert 'name="name"' in page.split('action="/workflows/import"')[1].split("</form>")[0]
    file = _export(client, ids["Invoices"]).content
    made = client.post("/workflows/import", data={"csrf_token": _page_token(client, "/"), "project_id": str(ids["finance"]),
                                                  "next": "/", "name": "  Invoices from the old server "},
                       files={"file": ("x.flowyard-workflow.json", file)}, follow_redirects=False)
    workflow_id = int(made.headers["location"].split("/")[2])
    api = client.post("/api/v1/workflows/import", json={"project_id": ids["finance"], "name": "By the API",
                                                         "file": _export(client, ids["Invoices"]).json()}, headers=API)
    with client.app.state.database.session() as db:
        assert db.get(Workflow, workflow_id).name == "Invoices from the old server"
        assert db.get(Workflow, api.json()["id"]).name == "By the API"
    script = (Path(__file__).resolve().parents[1] / "flowyard" / "static" / "js" / "app.js").read_text()
    assert "data-import-name" in script


def test_an_imported_file_brings_its_notes(client, world):
    """Plan 62: a workflow's notes go out with its file and come back with an import."""
    from flowyard import workflow_files

    people, ids = world
    sign_in(client, people["mia"])
    file = _export(client, ids["Invoices"], "false").json()
    file["definition"]["notes"] = [{"id": "n1", "text": "Pavel's token", "step": "h", "side": "bottom"}]
    made = client.post("/api/v1/workflows/import", json={"project_id": ids["finance"], "file": file}, headers=API)
    assert made.status_code == 201, made.text
    with client.app.state.database.session() as db:
        kept = db.get(Workflow, made.json()["id"]).uat_version.definition
        assert kept["notes"] == [{"id": "n1", "text": "Pavel's token", "step": "h", "side": "bottom"}]
        assert workflow_files.exported(kept, structure_only=False)["notes"] == kept["notes"]
