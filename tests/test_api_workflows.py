# SPDX-License-Identifier: AGPL-3.0-or-later
"""The workflows and tags API (/api/v1/workflows, /api/v1/tags): a workflow is visible exactly
when its project is (R3, R5), anything else is 404 and stays as it was (Review Focus 1 and 5), a
change needs an editor of the project (403 below that),
the list is searched, filtered, sorted and paged like the overview, and every change records its
audit event."""
from datetime import datetime

import pytest

from flowyard import projects, workflows
from flowyard.models import Project, Workflow
from tests._world import API, delete_meanwhile, events_after, last_event, set_role, sign_in, stored_workflow

ROLE_TOO_LOW = "You don't have permission for this in the project. Ask the project's owner."


def _names(response) -> list[str]:
    return [item["name"] for item in response.json()["items"]]


def test_the_api_needs_sign_in(world):
    client, _people, ids = world
    assert client.get("/api/v1/workflows").json() == {"error": "unauthenticated"}
    assert client.get("/api/v1/tags").status_code == 401
    assert client.get(f"/api/v1/workflows/{ids['Notes']}").status_code == 401
    for method, path in (("post", "/api/v1/workflows"), ("patch", f"/api/v1/workflows/{ids['Notes']}"),
                         ("post", f"/api/v1/workflows/{ids['Notes']}/duplicate"),
                         ("post", f"/api/v1/workflows/{ids['Notes']}/move")):
        assert getattr(client, method)(path, json={"name": "X"}, headers=API).status_code == 401
    assert client.delete(f"/api/v1/workflows/{ids['Notes']}", headers=API).status_code == 401
    assert stored_workflow(client.app.state.database, ids["Notes"])[0] == "Notes"


def test_a_workflow_as_json(world):
    client, people, ids = world
    body = sign_in(client, people["owner"]).get(f"/api/v1/workflows/{ids['Invoices']}").json()
    created, updated = body.pop("created_at"), body.pop("updated_at")
    mia = {"id": people["mia"].id, "name": "Mia"}
    assert body == {"id": ids["Invoices"], "name": "Invoices", "description": "", "time_saved_minutes": 0, "files_kept_hours": None,
                    "project": {"id": ids["finance"], "label": "Finance", "color": "#7db2ff"},
                    "tags": ["money", "shared"], "uat_version": 1, "production_version": None,
                    "created_by": mia, "updated_by": mia, "author_gone": []}  # plan 82: nothing asks to be saved
    assert datetime.fromisoformat(created).utcoffset().total_seconds() == 0
    assert datetime.fromisoformat(updated) >= datetime.fromisoformat(created)


def test_the_workflow_names_who_created_it_and_who_changed_it_last(world):
    client, people, ids = world
    sign_in(client, people["owner"]).patch(f"/api/v1/workflows/{ids['Invoices']}", json={"description": "Paid"},
                                           headers=API)
    body = client.get(f"/api/v1/workflows/{ids['Invoices']}").json()
    assert (body["created_by"], body["updated_by"]) == \
        ({"id": people["mia"].id, "name": "Mia"}, {"id": people["owner"].id, "name": "Olivia"})


def test_the_project_is_labelled_for_the_viewer(world):
    client, people, ids = world
    assert sign_in(client, people["mia"]).get(f"/api/v1/workflows/{ids['Notes']}").json()["project"]["label"] == \
        "Personal"
    assert sign_in(client, people["admin"]).get(f"/api/v1/workflows/{ids['Notes']}").json()["project"]["label"] == \
        "Personal: Mia"


# --- who sees what (Review Focus 1) -------------------------------------------------------------

@pytest.mark.parametrize(("viewer", "listed", "tags"), [
    ("owner", ["Invoices", "Plan"], ["money", "plan", "shared"]),
    ("admin", ["Invoices"], ["money", "shared"]),
    ("mia", ["Invoices", "Notes"], ["mia-only", "money", "shared"]),
    ("otto", ["List"], ["otto-only"]),
])
def test_the_list_and_the_tags_hold_what_the_viewer_sees(world, viewer, listed, tags):
    """The viewer's personal project and the team projects it may see; an admin's default list
    leaves out the personal projects of others (R5)."""
    client, people, _ids = world
    sign_in(client, people[viewer])
    response = client.get("/api/v1/workflows?sort=name")
    assert _names(response) == listed
    assert {key: response.json()[key] for key in ("total", "page", "pages")} == \
        {"total": len(listed), "page": 1, "pages": 1}
    assert client.get("/api/v1/tags").json() == {"items": tags, "total": len(tags), "page": 1, "pages": 1}


def test_search_and_tags_never_show_what_the_viewer_does_not_see(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    assert _names(client.get("/api/v1/workflows?q=list")) == []
    assert _names(client.get("/api/v1/workflows?q=otto")) == []
    assert _names(client.get("/api/v1/workflows?tag=otto-only")) == []
    assert _names(client.get("/api/v1/workflows?tag=shared&sort=name")) == ["Invoices", "Notes"]
    for path in (f"/api/v1/workflows?project={ids['otto']}", f"/api/v1/tags?project={ids['otto']}",
                 "/api/v1/workflows?project=999999", f"/api/v1/workflows/{ids['List']}"):
        response = client.get(path)
        assert (response.status_code, response.json()) == (404, {"error": "not_found"}), path


def test_an_admin_opens_the_personal_project_of_another_by_its_id(world):
    client, people, ids = world
    sign_in(client, people["admin"])
    assert _names(client.get(f"/api/v1/workflows?project={ids['mia']}")) == ["Notes"]
    assert client.get(f"/api/v1/tags?project={ids['mia']}").json()["items"] == ["mia-only", "shared"]
    assert client.get(f"/api/v1/workflows/{ids['List']}").status_code == 200


@pytest.mark.parametrize(("method", "path", "body"), [
    ("patch", "", {"name": "Mine"}),
    ("post", "/duplicate", {}),
    ("post", "/move", {"project_id": "mia"}),
    ("delete", "", None),
])
def test_a_workflow_the_viewer_does_not_see_is_not_found_and_unchanged(world, method, path, body):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    if body and body.get("project_id") == "mia":
        body = {"project_id": ids["mia"]}
    before = stored_workflow(database, ids["List"])
    kwargs = {"json": body} if body is not None else {}
    response = getattr(sign_in(client, people["mia"]), method)(f"/api/v1/workflows/{ids['List']}{path}",
                                                               headers=API, **kwargs)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert stored_workflow(database, ids["List"]) == before
    assert events_after(database, last) == []
    assert _names(sign_in(client, people["otto"]).get("/api/v1/workflows")) == ["List"]


@pytest.mark.parametrize("target", ["otto", "admin", "missing"])
def test_a_move_into_a_project_the_viewer_does_not_see_is_not_found(world, target):
    """Review Focus 5: a forged move into another's personal project (or one that does not exist)
    answers 404; nothing moves and nothing is recorded."""
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    project_id = 999999 if target == "missing" else ids[target]
    response = sign_in(client, people["mia"]).post(f"/api/v1/workflows/{ids['Notes']}/move",
                                                   json={"project_id": project_id}, headers=API)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert stored_workflow(database, ids["Notes"])[1] == ids["mia"]
    assert events_after(database, last) == []


def test_a_workflow_cannot_be_created_in_a_project_the_viewer_does_not_see(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    response = sign_in(client, people["otto"]).post("/api/v1/workflows",
                                                    json={"name": "Spy", "project_id": ids["finance"]}, headers=API)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert events_after(database, last) == []
    assert _names(sign_in(client, people["mia"]).get("/api/v1/workflows?sort=name")) == ["Invoices", "Notes"]


@pytest.mark.parametrize(("method", "path", "body"), [
    ("post", "", "new"),
    ("patch", "/{Invoices}", {"name": "Mine"}),
    ("post", "/{Invoices}/duplicate", {}),
    ("post", "/{Invoices}/move", "personal"),
    ("post", "/{Notes}/move", "finance"),
    ("delete", "/{Invoices}", None),
])
@pytest.mark.parametrize("role", ["viewer", "runner"])
def test_a_member_below_editor_sees_the_workflows_but_changes_none(world, role, method, path, body):
    """Mia sees Finance and its workflows, but as a viewer or runner she may not create, change,
    copy, move (out of it or into it) or delete one: 403, which says so (R4, R5), and nothing
    changes."""
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    set_role(database, ids["finance"], people["mia"], role)
    sign_in(client, people["mia"])
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}").status_code == 200
    body = {"new": {"name": "Spy", "project_id": ids["finance"]}, "personal": {"project_id": ids["mia"]},
            "finance": {"project_id": ids["finance"]}}.get(body, body) if isinstance(body, str) else body
    before = [stored_workflow(database, ids[name]) for name in ("Invoices", "Notes")]
    kwargs = {"json": body} if body is not None else {}
    response = getattr(client, method)("/api/v1/workflows" + path.format(**ids), headers=API, **kwargs)
    assert (response.status_code, response.json()) == (403, {"error": "forbidden", "message": ROLE_TOO_LOW})
    assert [stored_workflow(database, ids[name]) for name in ("Invoices", "Notes")] == before
    assert _names(client.get(f"/api/v1/workflows?project={ids['finance']}")) == ["Invoices"]
    assert events_after(database, last) == []


# --- changes ------------------------------------------------------------------------------------

def test_a_new_workflow_goes_to_the_personal_project(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    response = sign_in(client, people["otto"]).post("/api/v1/workflows", json={"name": " Report "}, headers=API)
    assert response.status_code == 201
    body = response.json()
    otto = {"id": people["otto"].id, "name": "Otto"}
    assert {key: body[key] for key in ("name", "description", "project", "tags", "uat_version",
                                       "production_version", "created_by", "updated_by")} == \
        {"name": "Report", "description": "", "project": {"id": ids["otto"], "label": "Personal", "color": "#a39fad"},
         "tags": [], "uat_version": 1, "production_version": None, "created_by": otto, "updated_by": otto}
    assert events_after(database, last) == [("workflow.created", people["otto"].id, "workflow", str(body["id"]),
                                             {"name": "Report", "project_id": ids["otto"]}, "testclient")]


def test_a_new_workflow_in_a_team_project(world):
    client, people, ids = world
    response = sign_in(client, people["mia"]).post("/api/v1/workflows",
                                                   json={"name": "Taxes", "project_id": ids["finance"]}, headers=API)
    assert (response.status_code, response.json()["project"]["label"]) == (201, "Finance")


def test_the_problems_of_a_new_workflow(world):
    client, people, _ids = world
    sign_in(client, people["mia"])
    response = client.post("/api/v1/workflows", json={"name": "  "}, headers=API)
    assert (response.status_code, response.json()) == (422, {"error": "invalid", "problems": [
        {"field": "name", "message": "Enter a name."}]})
    response = client.post("/api/v1/workflows", json={"name": "x" * 201}, headers=API)
    assert response.json()["problems"] == [{"field": "name", "message": "The name can have at most 200 characters."}]


@pytest.mark.parametrize(("path", "body"), [
    ("/api/v1/workflows", {"name": "Report", "tags": ["a"]}),
    ("/api/v1/workflows", {"name": "Report", "project_id": "1"}),
    ("/api/v1/workflows", {"name": "Report", "project_id": True}),
    ("/api/v1/workflows", {}),
    ("/api/v1/workflows/{id}/move", {}),
    ("/api/v1/workflows/{id}/move", {"project_id": 1.0}),
    ("/api/v1/workflows/{id}/duplicate", {"name": "Copy"}),
])
def test_a_body_of_another_shape_is_refused(world, path, body):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    response = sign_in(client, people["mia"]).post(path.format(id=ids["Notes"]), json=body, headers=API)
    assert (response.status_code, response.json()["error"]) == (422, "invalid")
    assert response.json()["problems"] and all(problem["field"] for problem in response.json()["problems"])
    assert events_after(database, last) == []


@pytest.mark.parametrize("body", [{"tags": "a, b"}, {"description": None, "x": 1}, {"tags": [1]}])
def test_a_change_of_another_shape_is_refused(world, body):
    client, people, ids = world
    response = sign_in(client, people["mia"]).patch(f"/api/v1/workflows/{ids['Notes']}", json=body, headers=API)
    assert (response.status_code, response.json()["error"]) == (422, "invalid")
    assert response.json()["problems"] and all(problem["field"] for problem in response.json()["problems"])


def test_a_change_keeps_what_the_body_does_not_name(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    sign_in(client, people["mia"])
    response = client.patch(f"/api/v1/workflows/{ids['Notes']}", json={"description": "Mine", "tags": [
        "shared", " Zed ", "zed", "Ann"]}, headers=API)
    assert response.status_code == 200
    assert (response.json()["description"], response.json()["tags"]) == ("Mine", ["Ann", "shared", "Zed"])
    response = client.patch(f"/api/v1/workflows/{ids['Notes']}", json={"name": "Notebook"}, headers=API)
    assert response.json()["name"] == "Notebook"
    assert stored_workflow(database, ids["Notes"]) == ("Notebook", ids["mia"], "Mine", ["Ann", "shared", "Zed"])
    workflow_id, mia = str(ids["Notes"]), people["mia"].id
    assert events_after(database, last) == [
        ("workflow.updated", mia, "workflow", workflow_id,
         {"changed": ["description", "tags"], "tags_added": ["Ann", "Zed"], "tags_removed": ["mia-only"]},
         "testclient"),
        ("workflow.renamed", mia, "workflow", workflow_id, {"from": "Notes", "to": "Notebook"}, "testclient")]


def test_a_change_to_the_same_values_records_nothing(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    sign_in(client, people["mia"])
    for body in ({"name": "Notes", "tags": ["shared", "mia-only"]}, {}, {"description": " "}):
        assert client.patch(f"/api/v1/workflows/{ids['Notes']}", json=body, headers=API).status_code == 200
    assert events_after(database, last) == []


def test_the_problems_of_a_change(world):
    client, people, ids = world
    response = sign_in(client, people["mia"]).patch(
        f"/api/v1/workflows/{ids['Notes']}", json={"name": "", "tags": ["x" * 51, "a,b"]}, headers=API)
    assert (response.status_code, response.json()) == (422, {"error": "invalid", "problems": [
        {"field": "name", "message": "Enter a name."},
        {"field": "tags", "message": "A tag can have at most 50 characters."},
        {"field": "tags", "message": "A tag contains characters that are not allowed."}]})
    assert stored_workflow(client.app.state.database, ids["Notes"])[0] == "Notes"


def test_duplicate(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    sign_in(client, people["mia"])
    for kwargs in ({"json": {}}, {"content": b"", "headers": {**API, "Content-Type": "application/json"}}):
        kwargs.setdefault("headers", API)
        response = client.post(f"/api/v1/workflows/{ids['Invoices']}/duplicate", **kwargs)
        assert response.status_code == 201
        body = response.json()
        assert (body["name"], body["project"]["id"], body["tags"], body["uat_version"]) == \
            ("Invoices (copy)", ids["finance"], ["money", "shared"], 1)
    events = events_after(database, last)
    assert [event[:3] + event[4:] for event in events] == [
        ("workflow.duplicated", people["mia"].id, "workflow", {"source_id": ids["Invoices"], "name": "Invoices (copy)"},
         "testclient")] * 2


def test_move(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    response = sign_in(client, people["mia"]).post(f"/api/v1/workflows/{ids['Notes']}/move",
                                                   json={"project_id": ids["finance"]}, headers=API)
    assert (response.status_code, response.json()["project"]) == \
        (200, {"id": ids["finance"], "label": "Finance", "color": "#7db2ff"})
    assert client.post(f"/api/v1/workflows/{ids['Notes']}/move", json={"project_id": ids["finance"]},
                       headers=API).status_code == 200
    assert events_after(database, last) == [("workflow.moved", people["mia"].id, "workflow", str(ids["Notes"]),
                                             {"from": ids["mia"], "to": ids["finance"]}, "testclient")]


def test_delete(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    sign_in(client, people["mia"])
    response = client.delete(f"/api/v1/workflows/{ids['Notes']}", headers=API)
    assert (response.status_code, response.content) == (204, b"")
    assert stored_workflow(database, ids["Notes"]) is None
    assert client.get(f"/api/v1/workflows/{ids['Notes']}").status_code == 404
    assert client.delete(f"/api/v1/workflows/{ids['Notes']}", headers=API).status_code == 404
    assert client.get("/api/v1/tags").json()["items"] == ["money", "shared"]
    assert events_after(database, last) == [("workflow.trashed", people["mia"].id, "workflow", str(ids["Notes"]),
                                             {"name": "Notes", "project_id": ids["mia"], "production_version": None},
                                             "testclient")]


# --- the list -----------------------------------------------------------------------------------

def test_the_list_is_searched_regardless_of_case_and_diacritics(world):
    client, people, _ids = world
    sign_in(client, people["otto"])
    for name in ("Účtenky", "Zálohy", "žádosti"):
        client.post("/api/v1/workflows", json={"name": name}, headers=API)
    assert _names(client.get("/api/v1/workflows?q=UCTENKY")) == ["Účtenky"]
    assert _names(client.get("/api/v1/workflows?sort=name")) == ["List", "Účtenky", "žádosti", "Zálohy"]
    assert _names(client.get("/api/v1/workflows?sort=created")) == ["žádosti", "Zálohy", "Účtenky", "List"]


def test_the_list_is_paged(world, monkeypatch):
    client, people, _ids = world
    monkeypatch.setattr(workflows, "PAGE_SIZE", 2)
    sign_in(client, people["otto"])
    for number in range(1, 5):
        client.post("/api/v1/workflows", json={"name": f"Flow {number}"}, headers=API)
    shown = []
    for page in (1, 2, 3):
        body = client.get(f"/api/v1/workflows?sort=name&page={page}").json()
        assert {key: body[key] for key in ("total", "page", "pages")} == {"total": 5, "page": page, "pages": 3}
        shown.append(_names(client.get(f"/api/v1/workflows?sort=name&page={page}")))
    assert shown == [["Flow 1", "Flow 2"], ["Flow 3", "Flow 4"], ["List"]]
    body = client.get("/api/v1/workflows?sort=name&page=9").json()
    assert (body["page"], [item["name"] for item in body["items"]]) == (3, ["List"])


@pytest.mark.parametrize("query", ["q=%00", "q=a%00b", "q=in%1F", "tag=%00", "tag=money%00", "tag=%1F",
                                   "q=in&tag=money%0A"])
def test_a_control_character_in_the_search_or_the_tag_matches_nothing(world, query):
    """As on the pages: no error on PostgreSQL, which refuses a NUL as a parameter, and no match."""
    client, people, _ids = world
    response = sign_in(client, people["mia"]).get(f"/api/v1/workflows?{query}")
    assert response.status_code == 200
    assert (response.json()["items"], response.json()["total"]) == ([], 0)


@pytest.mark.parametrize("query", ["sort=size", "page=0", "page=x", "project=x"])
def test_a_list_query_of_another_shape_is_refused(world, query):
    client, people, _ids = world
    response = sign_in(client, people["otto"]).get(f"/api/v1/workflows?{query}")
    assert (response.status_code, response.json()["error"]) == (422, "invalid")
    assert response.json()["problems"] and all(problem["field"] for problem in response.json()["problems"])


# --- gone between the check and the write -------------------------------------------------------

def test_a_change_to_a_workflow_deleted_meanwhile_is_not_found(world, monkeypatch):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    delete_meanwhile(monkeypatch, database, workflows, "_name", Workflow, ids["Notes"])
    response = sign_in(client, people["mia"]).patch(f"/api/v1/workflows/{ids['Notes']}",
                                                    json={"name": "Notebook", "tags": ["new"]}, headers=API)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert events_after(database, last) == []


def test_a_move_into_a_project_deleted_meanwhile_is_not_found(world, monkeypatch):
    client, people, ids = world
    database = client.app.state.database
    sign_in(client, people["owner"])
    target = client.post("/api/v1/projects", json={"name": "Sales"}, headers=API).json()["id"]
    last = last_event(database)
    delete_meanwhile(monkeypatch, database, projects, "get_visible", Project, target)
    response = client.post(f"/api/v1/workflows/{ids['Plan']}/move", json={"project_id": target}, headers=API)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert stored_workflow(database, ids["Plan"])[1] == ids["owner"]
    assert events_after(database, last) == []


def test_a_search_or_tag_past_the_page_s_cap_is_refused_at_its_field(world):
    """Left from the overview review: the API's q and tag had no cap (the page's field has 200)."""
    client, people, _ids = world
    sign_in(client, people["mia"])
    assert client.get("/api/v1/workflows", params={"q": "x" * 200}).status_code == 200
    for field in ("q", "tag"):
        answer = client.get("/api/v1/workflows", params={field: "x" * 201})
        assert answer.status_code == 422 and [problem["field"] for problem in answer.json()["problems"]] == [field]


def test_a_body_of_the_wrong_shape_names_its_field_in_the_reader_s_language(world):
    """Left from the overview plan: pydantic's 422 named no field and was English only."""
    client, people, _ids = world
    sign_in(client, people["mia"])
    wrong = client.post("/api/v1/workflows", json={"name": 5}, headers={"X-Flowyard": "1"})
    assert wrong.status_code == 422
    assert wrong.json() == {"error": "invalid",
                            "problems": [{"field": "name", "message": "This value does not fit here."}]}
    missing = client.post("/api/v1/workflows", json={}, headers={"X-Flowyard": "1", "Accept-Language": "cs"})
    assert missing.json()["problems"][0]["field"] == "name"
    with client.app.state.database.session() as db:
        db.get(type(people["mia"]), people["mia"].id).language = "cs"
    czech = client.post("/api/v1/workflows", json={}, headers={"X-Flowyard": "1"})
    assert czech.json()["problems"] == [{"field": "name", "message": "Vyplň tohle."}]


def test_a_body_that_is_no_json_names_no_field_and_many_wrong_items_answer_briefly(world):
    """Review of plan 11 (M4, M5): a body that is no JSON named its character offset as the field
    ("9"), and every wrong item of a long list had its problem (a 2 MB body answered 66 MB)."""
    client, people, ids = world
    sign_in(client, people["mia"])
    broken = client.post("/api/v1/workflows", content=b'{"name": ', headers={"X-Flowyard": "1",
                                                                           "Content-Type": "application/json"})
    assert broken.status_code == 422
    assert broken.json()["problems"] == [{"field": None, "message": "The body is not JSON."}]
    for count, field, problems in ((100, "tags.0", 20), (500, "tags", 1)):  # more than a list may have: said once
        many = client.patch(f"/api/v1/workflows/{ids['Notes']}", json={"tags": [1] * count}, headers={"X-Flowyard": "1"})
        assert many.status_code == 422 and len(many.json()["problems"]) == problems
        assert many.json()["problems"][0] == {"field": field, "message": "This value does not fit here."}
