# SPDX-License-Identifier: AGPL-3.0-or-later
"""API keys limited to chosen projects and workflows (design of the key selection, K1-K8): what a
key with a selection reads through the API, always within its base rights (a service key: the team
projects; a personal key: what its owner may read now), and what may be chosen.

The people and workflows are those of tests/_world.py (Olivia owns the instance, Adam is an admin,
Mia and Otto are members; Finance is a team project with Mia as an owner, holding Invoices), and a
team project Ops of Adam's with Backups and Deploy."""
from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from flowyard import api_keys, key_selection, projects, workflows
from flowyard.models import AuditEvent, Project, ProjectMember, User, Workflow
from flowyard.principals import KeyLimit
from tests._world import build


@pytest.fixture
def world(client):
    database = client.app.state.database
    people, ids = build(database)
    with database.session() as db:
        adam = db.get(User, people["admin"].id)
        ops = projects.create_team(db, adam, name="Ops", color="#5fd0ae", description="")
        ids["ops"] = ops.id
        for name in ("Backups", "Deploy"):
            ids[name] = workflows.create(db, adam, name=name, project_id=ops.id).id
    return client, people, ids


def service_key(client, people, *, project_ids=(), workflow_ids=(), scopes=("*",)) -> str:
    with client.app.state.database.session() as db:
        _key, token = api_keys.create_service(db, db.get(User, people["owner"].id), name="Limited", scopes=list(scopes),
                                              project_ids=list(project_ids), workflow_ids=list(workflow_ids))
    return token


def own_key(client, person, *, project_ids=(), workflow_ids=(), scopes=None) -> str:
    with client.app.state.database.session() as db:
        user = db.get(User, person.id)
        user.api_keys_override = "allow"
        _key, token = api_keys.create_personal(db, user, name="Mine", scopes=scopes,
                                               project_ids=list(project_ids), workflow_ids=list(workflow_ids))
    return token


def read(client, token: str, path: str):
    return client.get(path, headers={"Authorization": f"Bearer {token}"})


def names(client, token: str, path: str) -> list[str]:
    answer = read(client, token, path)
    assert answer.status_code == 200, (path, answer.status_code, answer.text)
    return sorted(item["name"] for item in answer.json()["items"])


def test_a_key_on_one_project_reads_that_project_only(world):
    client, people, ids = world
    token = service_key(client, people, project_ids=[ids["finance"]])
    assert names(client, token, "/api/v1/workflows") == ["Invoices"]
    assert names(client, token, "/api/v1/projects") == ["Finance"]
    assert read(client, token, f"/api/v1/projects/{ids['ops']}").status_code == 404
    assert read(client, token, f"/api/v1/workflows/{ids['Backups']}").status_code == 404
    finance = read(client, token, f"/api/v1/projects/{ids['finance']}").json()
    assert finance["workflow_count"] == 1


def test_a_key_on_one_workflow_sees_its_project_as_its_home_only(world):
    """Review Focus 1: neither the detail nor the count of the project tells of the others."""
    client, people, ids = world
    token = service_key(client, people, workflow_ids=[ids["Backups"]])
    assert names(client, token, "/api/v1/workflows") == ["Backups"]
    assert names(client, token, "/api/v1/projects") == ["Ops"]
    listed = read(client, token, "/api/v1/projects").json()["items"]
    assert [item["workflow_count"] for item in listed] == [1]
    assert read(client, token, f"/api/v1/projects/{ids['ops']}").json()["workflow_count"] == 1
    assert read(client, token, f"/api/v1/workflows/{ids['Deploy']}").status_code == 404


def test_projects_and_workflows_together(world):
    client, people, ids = world
    token = service_key(client, people, project_ids=[ids["finance"]], workflow_ids=[ids["Backups"]])
    assert names(client, token, "/api/v1/workflows") == ["Backups", "Invoices"]
    assert names(client, token, "/api/v1/projects") == ["Finance", "Ops"]


def test_tags_come_only_from_what_the_key_sees(world):
    client, people, ids = world
    token = service_key(client, people, project_ids=[ids["finance"]])
    tags = read(client, token, "/api/v1/tags").json()
    found = sorted(item["name"] if isinstance(item, dict) else item for item in tags.get("items", tags))
    assert found == ["money", "shared"]


def test_an_own_key_loses_a_project_with_its_owner(world):
    """Review Focus 2: the selection never reaches past what the owner may read now."""
    client, people, ids = world
    token = own_key(client, people["mia"], project_ids=[ids["finance"]])
    assert names(client, token, "/api/v1/workflows") == ["Invoices"]
    with client.app.state.database.session() as db:
        db.execute(delete(ProjectMember).where(ProjectMember.project_id == ids["finance"],
                                               ProjectMember.user_id == people["mia"].id))
    assert names(client, token, "/api/v1/workflows") == []
    assert read(client, token, f"/api/v1/workflows/{ids['Invoices']}").status_code == 404


def test_an_own_key_on_the_personal_project(world):
    client, people, ids = world
    token = own_key(client, people["mia"], project_ids=[ids["mia"]])
    assert names(client, token, "/api/v1/workflows") == ["Notes"]


def test_an_own_key_without_a_selection_reads_what_its_owner_reads(world):
    client, people, _ids = world
    token = own_key(client, people["mia"])
    assert names(client, token, "/api/v1/workflows") == ["Invoices", "Notes"]


def test_a_selection_gone_leaves_the_key_nothing(world):
    """Review Focus 4: a key whose chosen workflows are deleted reads nothing, never everything."""
    client, people, ids = world
    token = service_key(client, people, workflow_ids=[ids["Backups"]])
    with client.app.state.database.session() as db:
        db.execute(delete(Workflow).where(Workflow.id == ids["Backups"]))
    assert names(client, token, "/api/v1/workflows") == []
    assert names(client, token, "/api/v1/projects") == []
    token = service_key(client, people, project_ids=[ids["ops"]])
    with client.app.state.database.session() as db:
        db.execute(delete(Workflow).where(Workflow.project_id == ids["ops"]))
        db.execute(delete(Project).where(Project.id == ids["ops"]))
    assert names(client, token, "/api/v1/projects") == []


def test_the_areas_of_an_own_key(world):
    client, people, _ids = world
    token = own_key(client, people["mia"], scopes=["workflows:read"])
    assert read(client, token, "/api/v1/workflows").status_code == 200
    assert read(client, token, "/api/v1/projects").status_code == 403


def test_what_may_be_chosen(world):
    client, people, ids = world
    with client.app.state.database.session() as db:
        service = api_keys.selectable(db, db.get(User, people["owner"].id), "service")
        assert {project.label: [workflow.name for workflow in project.workflows] for project in service} == \
            {"Finance": ["Invoices"], "Ops": ["Backups", "Deploy"]}
        mia = api_keys.selectable(db, db.get(User, people["mia"].id), "personal")
        assert {project.id: [workflow.name for workflow in project.workflows] for project in mia} == \
            {ids["mia"]: ["Notes"], ids["finance"]: ["Invoices"]}


@pytest.mark.parametrize(("kind", "field", "chosen"), [
    ("service", "projects", "mia"),        # a personal project: never for a service key (R12)
    ("personal", "projects", "owner"),     # Olivia's personal project: Mia cannot see it
    ("personal", "workflows", "Plan"),     # Olivia's workflow
    ("service", "workflows", 999_999),     # nothing
])
def test_what_cannot_be_seen_cannot_be_chosen(world, kind, field, chosen):
    """Review Focus 3."""
    client, people, ids = world
    wanted = ids[chosen] if isinstance(chosen, str) else chosen
    chosen_ids = {"project_ids": [wanted]} if field == "projects" else {"workflow_ids": [wanted]}
    with client.app.state.database.session() as db:
        with pytest.raises(projects.Invalid) as refused:
            if kind == "service":
                api_keys.create_service(db, db.get(User, people["owner"].id), name="X", scopes=["*"], **chosen_ids)
            else:
                mia = db.get(User, people["mia"].id)
                mia.api_keys_override = "allow"
                api_keys.create_personal(db, mia, name="X", **chosen_ids)
        assert [problem.field for problem in refused.value.problems] == [field]


def test_rights_can_be_changed_later_with_an_audit(world):
    client, people, ids = world
    with client.app.state.database.session() as db:
        olivia = db.get(User, people["owner"].id)
        key, _token = api_keys.create_service(db, olivia, name="Later", scopes=["*"])
        api_keys.set_rights(db, olivia, key.id, scopes=["workflows:read"], project_ids=[ids["ops"]], workflow_ids=[])
        db.commit()
        stored = db.get(type(key), key.id)
        assert key_selection.limit_of(db, stored) == KeyLimit(frozenset({ids["ops"]}), frozenset())
        assert db.scalar(select(AuditEvent.action).where(AuditEvent.action == "api_key.rights_changed")) is not None
        api_keys.set_rights(db, olivia, key.id, scopes=["*"], project_ids=[], workflow_ids=[])
        assert key_selection.limit_of(db, db.get(type(key), key.id)) is None


# --- after the final review ----------------------------------------------------------------------

def test_saving_rights_keeps_the_choices_the_dialog_cannot_show(world):
    """I1: a choice in the trash (or out of the owner's reach) is not offered, so a form cannot send
    it; saving keeps it, and the key never opens up to everything."""
    client, people, ids = world
    with client.app.state.database.session() as db:
        olivia = db.get(User, people["owner"].id)
        key, _token = api_keys.create_service(db, olivia, name="Kept", scopes=["*"],
                                              workflow_ids=[ids["Backups"], ids["Invoices"]])
        workflows.delete(db, olivia, ids["Backups"])
        api_keys.set_rights(db, olivia, key.id, scopes=["*"], project_ids=[], workflow_ids=[ids["Invoices"]])
        assert key_selection.limit_of(db, key) == KeyLimit(frozenset(), frozenset({ids["Backups"], ids["Invoices"]}))
        # "Only selected" with nothing ticked that it can show: the hidden choice keeps it limited.
        api_keys.set_rights(db, olivia, key.id, scopes=["workflows:read"], project_ids=[], workflow_ids=[])
        assert key_selection.limit_of(db, key) == KeyLimit(frozenset(), frozenset({ids["Backups"]}))
        assert key_selection.hidden(db, olivia, key) == 1
        # "Everything (read)" is said in so many words: then it reads everything.
        api_keys.set_rights(db, olivia, key.id, scopes=["*"], project_ids=[], workflow_ids=[])
        assert key_selection.limit_of(db, key) is None


def test_an_own_key_with_only_selected_needs_an_area(world):
    """M1: "Only selected" with nothing ticked is refused, as for a service key."""
    client, people, _ids = world
    with client.app.state.database.session() as db:
        mia = db.get(User, people["mia"].id)
        mia.api_keys_override = "allow"
        with pytest.raises(projects.Invalid) as refused:
            api_keys.create_personal(db, mia, name="Empty", scopes=[])
        assert [problem.field for problem in refused.value.problems] == ["scopes"]


def test_the_counts_leave_out_what_is_in_the_trash(world):
    """M7: the list of keys counts only live choices."""
    client, people, ids = world
    with client.app.state.database.session() as db:
        olivia = db.get(User, people["owner"].id)
        key, _token = api_keys.create_service(db, olivia, name="Counted", scopes=["*"],
                                              workflow_ids=[ids["Backups"], ids["Deploy"]])
        workflows.delete(db, olivia, ids["Backups"])
        assert key_selection.counts(db, [key.id]) == {key.id: (0, 1)}


def test_the_api_says_a_key_is_limited(world):
    """M8: GET /api/v1/api-keys tells a limited key and its counts."""
    client, people, ids = world
    service_key(client, people, workflow_ids=[ids["Backups"]])
    from tests._world import sign_in
    sign_in(client, people["owner"])
    listed = {item["name"]: item for item in client.get("/api/v1/api-keys").json()["items"]}
    assert listed["Limited"]["limited"] is True and listed["Limited"]["selection"] == {"projects": 0, "workflows": 1}
