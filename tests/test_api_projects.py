# SPDX-License-Identifier: AGPL-3.0-or-later
"""The projects API (/api/v1/projects): who sees which project (R3, R5: ?all=1 only for admins),
404 for what somebody may not see, team projects created only by admins (R2, R6) and changed by
the owners of the project (R4; 403 for a member below owner), problems at their fields and an
audit event for every change."""
from datetime import datetime

import pytest
from sqlalchemy import select

from flowyard import projects
from flowyard.models import PERSONAL_COLOR, Project, ProjectMember, User
from tests._world import API, build, delete_meanwhile, events_after, last_event, set_role, sign_in

ROLE_TOO_LOW = "You don't have permission for this in the project. Ask the project's owner."


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def _labels(response) -> list[str]:
    return [item["label"] for item in response.json()["items"]]


def _stored(client, project_id):
    with client.app.state.database.session() as db:
        project = db.get(Project, project_id)  # one in the trash counts as gone: nobody sees it
        return None if project is None or project.deleted_at is not None else (project.name, project.color,
                                                                              project.description)


def test_the_api_needs_sign_in(world):
    client, _people, ids = world
    assert client.get("/api/v1/projects").json() == {"error": "unauthenticated"}
    assert client.get(f"/api/v1/projects/{ids['finance']}").status_code == 401
    response = client.post("/api/v1/projects", json={"name": "Sales"}, headers=API)
    assert (response.status_code, response.json()) == (401, {"error": "unauthenticated"})
    assert client.patch(f"/api/v1/projects/{ids['finance']}", json={"name": "X"}, headers=API).status_code == 401
    assert client.delete(f"/api/v1/projects/{ids['finance']}", headers=API).status_code == 401


def test_a_project_as_json(world):
    client, people, ids = world
    body = sign_in(client, people["mia"]).get(f"/api/v1/projects/{ids['finance']}").json()
    created, updated = body.pop("created_at"), body.pop("updated_at")
    assert body == {"id": ids["finance"], "kind": "team", "name": "Finance", "label": "Finance", "color": "#7db2ff",
                    "description": "Money", "workflow_count": 1}
    assert datetime.fromisoformat(created).utcoffset().total_seconds() == 0
    assert datetime.fromisoformat(updated) >= datetime.fromisoformat(created)
    personal = client.get(f"/api/v1/projects/{ids['mia']}").json()
    assert (personal["kind"], personal["name"], personal["label"], personal["workflow_count"]) == \
        ("personal", "", "Personal", 1)


@pytest.mark.parametrize(("viewer", "query", "labels"), [
    ("owner", "", ["Personal", "Finance"]),
    ("owner", "?all=1", ["Personal", "Finance", "Personal: Adam", "Personal: Mia", "Personal: Otto"]),
    ("admin", "?all=1", ["Personal", "Finance", "Personal: Mia", "Personal: Olivia", "Personal: Otto"]),
    ("mia", "", ["Personal", "Finance"]),
    ("mia", "?all=1", ["Personal", "Finance"]),
    ("otto", "?all=1", ["Personal"]),
])
def test_the_list_holds_what_the_viewer_sees(world, viewer, query, labels):
    """The default list holds the viewer's personal project and the team projects it may see;
    ?all=1 adds the personal projects of others for admins only (R5), anybody else gets the same."""
    client, people, _ids = world
    response = sign_in(client, people[viewer]).get(f"/api/v1/projects{query}")
    assert _labels(response) == labels
    assert {key: response.json()[key] for key in ("total", "page", "pages")} == \
        {"total": len(labels), "page": 1, "pages": 1}


def test_the_list_counts_the_workflows(world):
    client, people, _ids = world
    items = sign_in(client, people["owner"]).get("/api/v1/projects?all=1").json()["items"]
    assert {item["label"]: item["workflow_count"] for item in items} == \
        {"Personal": 1, "Finance": 1, "Personal: Adam": 0, "Personal: Mia": 1, "Personal: Otto": 1}


@pytest.mark.parametrize(("viewer", "project", "status"), [
    ("mia", "otto", 404), ("otto", "finance", 404), ("otto", "mia", 404), ("mia", "finance", 200),
    ("admin", "otto", 200), ("owner", "mia", 200),
])
def test_a_project_opens_only_for_who_sees_it(world, viewer, project, status):
    """Somebody else's project is 404, the same as one that does not exist (Review Focus 1); an
    admin opens any by its id (R5)."""
    client, people, ids = world
    response = sign_in(client, people[viewer]).get(f"/api/v1/projects/{ids[project]}")
    assert response.status_code == status
    if status == 404:
        assert response.json() == {"error": "not_found"}


@pytest.mark.parametrize("project_id", ["0", "-1", "999999", str(2**40)])
def test_a_missing_project_is_not_found(world, project_id):
    client, people, _ids = world
    response = sign_in(client, people["owner"]).get(f"/api/v1/projects/{project_id}")
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})


def test_an_admin_creates_a_team_project(world):
    client, people, _ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    response = sign_in(client, people["admin"]).post(
        "/api/v1/projects", json={"name": " Marketing ", "color": "#5fd0ae", "description": "Ads"}, headers=API)
    assert response.status_code == 201
    body = response.json()
    assert {key: body[key] for key in ("kind", "name", "label", "color", "description", "workflow_count")} == \
        {"kind": "team", "name": "Marketing", "label": "Marketing", "color": "#5fd0ae", "description": "Ads",
         "workflow_count": 0}
    assert events_after(database, last) == [("project.created", people["admin"].id, "project", str(body["id"]),
                                             {"kind": "team", "name": "Marketing"}, "testclient")]
    assert "Marketing" in _labels(client.get("/api/v1/projects"))


def test_a_new_project_gets_a_colour_of_its_own_without_a_description_by_default(world):
    """Without a colour the project gets the one the form would offer: far from the hue of Finance
    (#7db2ff)."""
    client, people, _ids = world
    with client.app.state.database.session() as db:
        offered = projects.suggest_color(db, db.get(User, people["owner"].id))
    body = sign_in(client, people["owner"]).post("/api/v1/projects", json={"name": "Sales"}, headers=API).json()
    assert (body["color"], body["description"]) == (offered, "")
    assert offered not in ("#7db2ff", PERSONAL_COLOR)


@pytest.mark.parametrize(("sent", "stored"), [("#ABC", "#aabbcc"), ("#7DB2FF", "#7db2ff")])
def test_the_api_takes_a_colour_in_any_case_and_answers_six_lowercase_digits(world, sent, stored):
    client, people, ids = world
    body = sign_in(client, people["owner"]).post("/api/v1/projects", json={"name": "Sales", "color": sent},
                                                 headers=API).json()
    assert body["color"] == stored
    changed = client.patch(f"/api/v1/projects/{ids['finance']}", json={"color": sent.lower()}, headers=API)
    assert (changed.status_code, changed.json()["color"]) == (200, stored)


def test_a_member_creates_a_project(world):
    """The owner, 3. 12.: any member makes a team project and owns it (only admins did before)."""
    client, people, _ids = world
    response = sign_in(client, people["mia"]).post("/api/v1/projects", json={"name": "Sales"}, headers=API)
    assert response.status_code == 201
    with client.app.state.database.session() as db:
        assert db.scalar(select(Project).where(Project.name == "Sales")).kind == "team"


def test_the_problems_of_a_new_project_are_listed_at_their_fields(world):
    client, people, _ids = world
    sign_in(client, people["owner"])
    response = client.post("/api/v1/projects", json={"name": "", "color": "pink", "description": "x" * 501},
                           headers=API)
    assert response.status_code == 422
    assert response.json() == {"error": "invalid", "problems": [
        {"field": "name", "message": "Enter a name."},
        {"field": "color", "message": "Choose a color."},
        {"field": "description", "message": "The description can have at most 500 characters."}]}
    response = client.post("/api/v1/projects", json={"name": "x" * 101}, headers=API)
    assert response.json()["problems"] == [{"field": "name", "message": "The name can have at most 100 characters."}]
    response = client.post("/api/v1/projects", json={"name": "FINANCE"}, headers=API)
    assert response.json()["problems"] == [{"field": "name", "message": "A project with this name exists already."}]


def test_the_problems_are_in_the_language_of_the_user(world):
    client, people, _ids = world
    with client.app.state.database.session() as db:
        db.merge(people["owner"]).language = "cs"
    response = sign_in(client, people["owner"]).post("/api/v1/projects", json={"name": "x" * 101}, headers=API)
    assert response.json()["problems"] == [{"field": "name", "message": "Název může mít nejvýš 100 znaků."}]


@pytest.mark.parametrize("body", [
    {"name": "Sales", "owner_user_id": 1},  # an unknown key
    {"name": 5},
    {"name": "Sales", "color": 5},
    {"color": "#7db2ff"},  # no name
    ["Sales"],
])
def test_a_body_of_another_shape_is_refused(world, body):
    client, people, _ids = world
    response = sign_in(client, people["owner"]).post("/api/v1/projects", json=body, headers=API)
    assert (response.status_code, response.json()["error"]) == (422, "invalid")
    # each problem at its field; a body that is no object at all is the body's (field None)
    assert response.json()["problems"] and all(problem["field"] or isinstance(body, list)
                                               for problem in response.json()["problems"])


def test_an_admin_changes_only_what_the_body_names(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    sign_in(client, people["admin"])
    response = client.patch(f"/api/v1/projects/{ids['finance']}", json={"name": "Finance team"}, headers=API)
    assert (response.status_code, response.json()["name"], response.json()["workflow_count"]) == \
        (200, "Finance team", 1)
    assert _stored(client, ids["finance"]) == ("Finance team", "#7db2ff", "Money")
    client.patch(f"/api/v1/projects/{ids['finance']}", json={"color": "#f07a7a", "description": "Bills"}, headers=API)
    assert _stored(client, ids["finance"]) == ("Finance team", "#f07a7a", "Bills")
    project_id = str(ids["finance"])
    assert events_after(database, last) == [
        ("project.renamed", people["admin"].id, "project", project_id, {"from": "Finance", "to": "Finance team"},
         "testclient"),
        ("project.updated", people["admin"].id, "project", project_id, {"changed": ["color", "description"]},
         "testclient")]


def test_a_save_without_a_change_records_nothing(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    response = sign_in(client, people["owner"]).patch(
        f"/api/v1/projects/{ids['finance']}", json={"name": "Finance", "color": "#7db2ff"}, headers=API)
    assert response.status_code == 200
    assert client.patch(f"/api/v1/projects/{ids['finance']}", json={}, headers=API).status_code == 200
    assert events_after(database, last) == []


def test_the_problems_of_a_change_are_listed(world):
    client, people, ids = world
    response = sign_in(client, people["owner"]).patch(
        f"/api/v1/projects/{ids['finance']}", json={"name": " ", "color": "pink"}, headers=API)
    assert (response.status_code, response.json()) == (422, {"error": "invalid", "problems": [
        {"field": "name", "message": "Enter a name."}, {"field": "color", "message": "Choose a color."}]})
    assert client.patch(f"/api/v1/projects/{ids['finance']}", json={"kind": "personal"},
                        headers=API).status_code == 422
    assert _stored(client, ids["finance"]) == ("Finance", "#7db2ff", "Money")


@pytest.mark.parametrize("role", ["viewer", "runner", "editor"])
def test_a_member_below_owner_sees_a_team_project_but_cannot_change_it(world, role):
    """Only an owner of the project changes and deletes it (R4); a member who sees it gets 403,
    which says so, and nothing changes (R5)."""
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    set_role(database, ids["finance"], people["mia"], role)
    sign_in(client, people["mia"])
    assert client.get(f"/api/v1/projects/{ids['finance']}").status_code == 200
    response = client.patch(f"/api/v1/projects/{ids['finance']}", json={"name": "Mine"}, headers=API)
    assert (response.status_code, response.json()) == (403, {"error": "forbidden", "message": ROLE_TOO_LOW})
    response = client.delete(f"/api/v1/projects/{ids['finance']}", headers=API)
    assert (response.status_code, response.json()) == (403, {"error": "forbidden", "message": ROLE_TOO_LOW})
    assert _stored(client, ids["finance"]) == ("Finance", "#7db2ff", "Money")
    assert events_after(database, last) == []


def test_an_owner_of_the_project_changes_it_without_being_an_admin(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    response = sign_in(client, people["mia"]).patch(f"/api/v1/projects/{ids['finance']}", json={"color": "#f07a7a"},
                                                    headers=API)
    assert (response.status_code, response.json()["color"]) == (200, "#f07a7a")
    assert [(action, actor) for action, actor, *_rest in events_after(database, last)] == \
        [("project.updated", people["mia"].id)]


def test_nobody_changes_a_project_they_do_not_see(world):
    client, people, ids = world
    sign_in(client, people["otto"])
    assert client.patch(f"/api/v1/projects/{ids['mia']}", json={"color": "#f07a7a"}, headers=API).status_code == 404
    assert client.delete(f"/api/v1/projects/{ids['mia']}", headers=API).status_code == 404
    assert client.patch("/api/v1/projects/999999", json={"color": "#f07a7a"}, headers=API).status_code == 404


def test_a_personal_project_is_neither_changed_nor_deleted(world):
    client, people, ids = world
    sign_in(client, people["owner"])
    response = client.patch(f"/api/v1/projects/{ids['owner']}", json={"name": "Mine"}, headers=API)
    assert (response.status_code, response.json()) == (422, {"error": "invalid", "problems": [
        {"field": None, "message": "A personal project cannot be changed."}]})
    response = client.delete(f"/api/v1/projects/{ids['mia']}", headers=API)
    assert (response.status_code, response.json()) == (422, {"error": "invalid", "problems": [
        {"field": None, "message": "A personal project cannot be deleted."}]})


def test_an_admin_deletes_an_empty_team_project(world):
    client, people, _ids = world
    database = client.app.state.database
    sign_in(client, people["owner"])
    project_id = client.post("/api/v1/projects", json={"name": "Sales"}, headers=API).json()["id"]
    last = last_event(database)
    response = client.delete(f"/api/v1/projects/{project_id}", headers=API)
    assert (response.status_code, response.content) == (204, b"")
    assert _stored(client, project_id) is None
    with database.session() as db:
        # in the trash with its members, for a restore (design of the trash, T3)
        assert db.scalars(select(ProjectMember).where(ProjectMember.project_id == project_id)).all() != []
    assert events_after(database, last) == [("project.trashed", people["owner"].id, "project", str(project_id),
                                             {"name": "Sales"}, "testclient")]
    assert client.get(f"/api/v1/projects/{project_id}").status_code == 404


def test_a_team_project_with_workflows_is_not_deleted(world):
    client, people, ids = world
    response = sign_in(client, people["owner"]).delete(f"/api/v1/projects/{ids['finance']}", headers=API)
    assert (response.status_code, response.json()) == (422, {"error": "invalid", "problems": [
        {"field": None, "message": "Move or delete its workflows first."}]})
    assert _stored(client, ids["finance"]) is not None


@pytest.mark.parametrize(("method", "step"), [("patch", "_team_problems"), ("delete", "_has_workflows")])
def test_a_project_deleted_meanwhile_is_not_found(world, monkeypatch, method, step):
    """Deleted by another request between the check and the write: 404 like a missing project,
    not a server error, and no audit event."""
    client, people, _ids = world
    database = client.app.state.database
    sign_in(client, people["owner"])
    project_id = client.post("/api/v1/projects", json={"name": "Sales"}, headers=API).json()["id"]
    last = last_event(database)
    delete_meanwhile(monkeypatch, database, projects, step, Project, project_id)
    kwargs = {"json": {"name": "Sales team"}} if method == "patch" else {}
    response = getattr(client, method)(f"/api/v1/projects/{project_id}", headers=API, **kwargs)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert events_after(database, last) == []
