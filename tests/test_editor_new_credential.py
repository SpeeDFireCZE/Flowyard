# SPDX-License-Identifier: AGPL-3.0-or-later
"""A new credential from the editor (spec 2026-11-29-flowyard-editor-new-credential-design.md; plan 25, Task 1):
the form's description for a step's slot, and POST /api/v1/credentials taking the scope, the vault and the
secrets of the vault."""
from __future__ import annotations

import pytest

from flowyard import i18n
from flowyard.credentials import service
from flowyard.models import Project, User, WorkflowMember
from flowyard.secrets import connections, keys
from tests._world import API, build, sign_in
from tests.fakes import vaults


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    fake = vaults.Vault()
    server, address = vaults.start(fake)
    with client.app.state.database.session() as db:
        ids["store"] = connections.create(db, people["owner"], client.app.state.secret_box, name="Company Vault",
                                          kind="vault", values={"address": address, "auth": "token",
                                                                "token": "vault-t0ken"}).id
        finance_key = keys.key_of(db, db.get(Project, ids["finance"]))
        other_key = keys.key_of(db, db.get(Project, ids["mia"]))
    fake.put("flowyard/production/shared", {"token": "shared-tok"}, {"flowyard": finance_key})
    fake.put("flowyard/production/mine", {"token": "mine-tok"}, {"flowyard": other_key})
    yield client, people, ids, fake
    server.shutdown()
    server.server_close()


def form_of(client, workflow_id, types="bearer,smtp,nonsense"):
    return client.get(f"/api/v1/workflows/{workflow_id}/credential-form?types={types}")


def test_the_form_describes_the_kinds_a_slot_takes(world):
    client, people, ids, fake = world
    with client.app.state.database.session() as db:
        db.get(User, people["mia"].id).language = "cs"
    sign_in(client, people["mia"])
    answer = form_of(client, ids["Invoices"])
    assert answer.status_code == 200
    found = answer.json()
    assert found["may_create"] is True and found["reason"] is None
    assert found["project"] == {"id": ids["finance"], "name": "Finance"}
    assert found["workflow"] == {"id": ids["Invoices"], "name": "Invoices"}
    assert found["stores"] == [{"id": ids["store"], "name": "Company Vault"}]
    assert [kind["kind"] for kind in found["kinds"]] == ["bearer", "smtp"]  # Flowyard's order, the unknown left out
    bearer, smtp = found["kinds"]
    assert bearer["label"] == i18n.translate("Bearer token", "cs") and bearer["hosts"] is True
    assert smtp["label"] == "E-mail (SMTP)"  # in the person's language
    assert bearer["fields"] == [{"name": "token", "label": i18n.translate("Token", "cs"), "input": "password",
                                 "choices": None, "hint": None, "referable": True}]
    assert smtp["hosts"] is False
    by_name = {field["name"]: field for field in smtp["fields"]}
    assert [field["name"] for field in smtp["fields"]] == [name for name in (
        "host", "port", "security", "user", "password", "from") if name in by_name]
    assert by_name["security"]["label"] == "Zabezpečení"
    assert by_name["security"]["input"] == "choice" and by_name["security"]["choices"][0] == [
        "starttls", i18n.translate("STARTTLS, usually port 587", "cs")]
    assert by_name["port"]["hint"] == i18n.translate("Empty: the service's own.", "cs") and not by_name["port"]["referable"]
    assert by_name["password"]["input"] == "password" and by_name["host"]["input"] == "text"
    lines = form_of(client, ids["Invoices"], "ssh").json()["kinds"][0]["fields"]
    assert {field["name"]: field["input"] for field in lines}["private_key"] == "lines"


def test_who_may_create_is_said_and_another_s_workflow_is_not_found(world):
    """Review Focus 4: one who edits the workflow by a grant on it is no editor of its project."""
    client, people, ids, fake = world
    sign_in(client, people["otto"])
    assert form_of(client, ids["Invoices"]).status_code == 404
    assert form_of(client, ids["Notes"]).status_code == 404
    with client.app.state.database.session() as db:
        db.add(WorkflowMember(workflow_id=ids["Invoices"], user_id=people["otto"].id, role="editor",
                              added_by=people["mia"].id))
    found = form_of(client, ids["Invoices"]).json()
    assert found["may_create"] is False and found["reason"] == i18n.translate(service.MAY_NOT_CREATE)
    assert found["stores"] == []  # the connected vaults are no business of one who may not make one (review M2)
    # nor the default one's id and name (security review of 7. 12., L2)
    assert (found["store_default"], found["store_default_name"], found["store_chosen"]) == ("", "", False)


def test_the_api_makes_a_credential_of_one_workflow_in_a_vault(world):
    client, people, ids, fake = world
    sign_in(client, people["mia"])
    body = {"project": ids["finance"], "name": "Vaulted", "type": "bearer", "production": {"token": "typed-s3cret"},
            "production_hosts": "api.example.com", "workflow": ids["Invoices"], "store": ids["store"]}
    made = client.post("/api/v1/credentials", json=body, headers=API)
    assert made.status_code == 201, made.text
    assert made.json()["workflow"] == ids["Invoices"] and made.json()["store"] == "Company Vault"
    own = [entry for entry in fake.entries.values() if entry["custom_metadata"].get("flowyard_own")]
    assert [entry["data"] for entry in own] == [{"token": "typed-s3cret"}]
    referenced = client.post("/api/v1/credentials", headers=API, json={
        **body, "name": "Referenced", "production": {"token": ""},
        "references": {"production": {"token": "shared#token"}}})
    assert referenced.status_code == 201, referenced.text
    foreign = client.post("/api/v1/credentials", headers=API, json={
        **body, "name": "Foreign", "production": {"token": ""}, "references": {"production": {"token": "mine#token"}}})
    assert foreign.status_code == 422 and [one["field"] for one in foreign.json()["problems"]] == ["production.token"]
    elsewhere = client.post("/api/v1/credentials", headers=API, json={**body, "name": "Elsewhere",
                                                                      "workflow": ids["Notes"]})
    assert elsewhere.status_code == 422 and [one["field"] for one in elsewhere.json()["problems"]] == ["workflow"]


def test_an_environment_other_than_production_or_uat_is_refused_not_a_server_error(world):
    """Review of plan 25, M3."""
    client, people, ids, fake = world
    sign_in(client, people["mia"])
    answer = client.post("/api/v1/credentials", headers=API, json={
        "project": ids["finance"], "name": "Staging", "type": "bearer", "production": {"token": "typed"},
        "production_hosts": "api.example.com", "store": ids["store"],
        "references": {"staging": {"token": "shared#token"}}})
    assert answer.status_code == 422 and [one["field"] for one in answer.json()["problems"]] == [
        "references.staging.[key]"]


def test_an_old_body_still_makes_one_for_the_whole_project(world):
    client, people, ids, fake = world
    sign_in(client, people["mia"])
    made = client.post("/api/v1/credentials", headers=API, json={
        "project": ids["finance"], "name": "Old", "type": "bearer", "production": {"token": "old-s3cret"},
        "production_hosts": "api.example.com"})
    assert made.status_code == 201, made.text
    assert made.json()["workflow"] is None and made.json()["store"] is None


def test_the_page_and_the_window_hide_the_same_fields(world):
    """Review of plan 25, M8: one rule says which value is typed hidden, on the page and in the editor's window."""
    import re

    from flowyard.web.credential_form import PASSWORD_FIELDS, VALUE_FIELDS, describe_kinds

    client, people, ids, fake = world
    sign_in(client, people["mia"])
    page = client.get("/credentials").text
    hidden = {name for name in VALUE_FIELDS
              if re.search(rf'<input type="password" id="field-production_{name}"', page)}
    assert hidden == {name for name in VALUE_FIELDS if name in PASSWORD_FIELDS} != set()
    drawn = {field["name"]: field["input"] for kind in describe_kinds(service.FIELDS) for field in kind["fields"]}
    assert {name for name, kind in drawn.items() if kind == "password"} == set(PASSWORD_FIELDS) & set(drawn)


def test_the_form_starts_in_the_admin_s_place_and_says_when_the_choice_is_the_admin_s(world):
    """The owner, 7. 12.: the editor's window of a new credential starts where an admin chose; with the choice off it
    says the place instead of offering one."""
    from flowyard import instance_settings

    client, people, ids, _fake = world
    sign_in(client, people["mia"])
    found = form_of(client, ids["Invoices"]).json()
    assert (found["store_default"], found["store_default_name"], found["store_chosen"]) == ("", "Flowyard", True)
    with client.app.state.database.session() as db:
        instance_settings.set_credential_store_policy(db, ids["store"], locked=True, actor=people["owner"], ip=None)
        db.commit()
    found = form_of(client, ids["Invoices"]).json()
    assert (found["store_default"], found["store_default_name"], found["store_chosen"]) == \
        (str(ids["store"]), "Company Vault", False)
