# SPDX-License-Identifier: AGPL-3.0-or-later
"""The API of credentials (spec 2026-11-29-flowyard-credentials-design.md; plan 21, Task 6): read without
values (a key with credentials:read, names of team projects' only), changes in a session only, and the
credentials the editor offers a step."""
from __future__ import annotations

import json

import pytest

from flowyard.credentials import service
from tests._world import API, build, set_role, sign_in
from tests.test_api_log import service_key


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def made(client, people, ids, kind="bearer", name="Payments", values=None):
    with client.app.state.database.session() as db:
        return service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name=name,
                              type=kind, production=values or {"token": "prod-s3cret"}, production_hosts="api.example.com").id


def test_create_read_change_delete_and_never_a_value(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    answer = client.post("/api/v1/credentials", headers=API, json={
        "project": ids["finance"], "name": "Mail", "type": "basic", "production": {"user": "ada", "password": "pa55word"},
        "production_hosts": "smtp.example.com"})
    assert answer.status_code == 201 and "pa55word" not in answer.text
    made_id = answer.json()["id"]
    assert answer.json()["set"] == {"production": ["password", "user"], "uat": []}
    listed = client.get("/api/v1/credentials", headers=API).json()
    assert [one["name"] for one in listed["items"]] == ["Mail"] and "pa55word" not in json.dumps(listed)
    changed = client.patch(f"/api/v1/credentials/{made_id}", headers=API, json={"production": {"password": ""},
                                                                                 "uat": {"user": "u", "password": "p"},
                                                                                 "uat_hosts": "uat.example.com"})
    assert changed.status_code == 200 and changed.json()["set"]["uat"] == ["password", "user"]
    refused = client.post("/api/v1/credentials", headers=API, json={"project": ids["finance"], "name": "Mail", "type": "x",
                                                                     "production": {}})
    assert refused.status_code == 422 and {problem["field"] for problem in refused.json()["problems"]} >= {"name", "type"}
    assert client.delete(f"/api/v1/credentials/{made_id}", headers=API).status_code == 204
    assert client.get(f"/api/v1/credentials/{made_id}", headers=API).status_code == 404


def test_sharing_through_the_api(world):
    client, people, ids = world
    credential = made(client, people, ids)
    sign_in(client, people["mia"])
    shared = client.post(f"/api/v1/credentials/{credential}/members", headers=API,
                         json={"user_id": people["otto"].id, "role": "user"})
    assert shared.status_code == 201
    # its maker owns it (review of plan 21, I3), Otto uses it
    assert [member["role"] for member in client.get(f"/api/v1/credentials/{credential}/members", headers=API).json()] == \
        ["owner", "user"]
    assert client.delete(f"/api/v1/credentials/{credential}/members/{shared.json()['id']}", headers=API).status_code == 204


def test_a_key_reads_names_of_team_projects_and_changes_nothing(client, world):
    _client, people, ids = world
    made(client, people, ids)
    token = service_key(client, ["credentials:read"])
    listed = client.get("/api/v1/credentials", headers={"Authorization": f"Bearer {token}"})
    assert listed.status_code == 200 and [one["name"] for one in listed.json()["items"]] == ["Payments"]
    assert listed.json()["items"][0]["set"] is None
    other = service_key(client, ["workflows:read"])
    assert client.get("/api/v1/credentials", headers={"Authorization": f"Bearer {other}"}).status_code == 403
    refused = client.post("/api/v1/credentials", headers={"Authorization": f"Bearer {token}"},
                          json={"project": ids["finance"], "name": "X", "type": "bearer", "production": {"token": "t"}, "production_hosts": "api.example.com"})
    assert refused.status_code == 403


def test_the_editor_gets_what_the_person_may_use_for_a_step(world):
    client, people, ids = world
    bearer = made(client, people, ids)
    made(client, people, ids, kind="secret", name="Signing", values={"secret": "k"})
    sign_in(client, people["mia"])
    offered = client.get(f"/api/v1/workflows/{ids['Invoices']}/credentials?types=bearer,header", headers=API).json()
    assert offered == {"choices": [{"id": bearer, "name": "Payments", "type": "bearer", "project": "Finance"}]}
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    sign_in(client, people["otto"])
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/credentials", headers=API).json() == {"choices": []}
