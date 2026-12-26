# SPDX-License-Identifier: AGPL-3.0-or-later
"""Saving a workflow's definition (design of the editor, E4; design 0.1, M22): Save to UAT keeps
an unfinished workflow (warnings), Save to production wants a complete one; each save is a new
version unless the content is that of the newest; a save from an older version than the newest
is a conflict that says who saved meanwhile; a webhook's path is unique in its environment.

The world is that of tests/test_workflow_roles.py: Finance (Invoices, Budget) with Mia as an owner,
Otto a member without a role there."""
from __future__ import annotations

import pytest
from sqlalchemy import delete, func, select

from flowyard import definitions, workflow_versions, workflows
from flowyard.models import AuditEvent, User, Workflow, WorkflowVersion
from flowyard.projects import NotFound
from flowyard.roles import Forbidden
from tests._world import API, set_role, sign_in
from tests.test_workflow_roles import build_roles_world, world  # noqa: F401 - the fixture

TRIGGER = {"id": "t", "name": "Manual trigger", "type": "manualTrigger", "type_version": 1, "position": [0, 0],
           "params": {}, "credentials": {}, "settings": {}}


def hook(path, node_id="w"):
    return {"id": node_id, "name": "Webhook", "type": "webhookTrigger", "type_version": 1, "position": [0, 0],
            "params": {"path": path, "method": "POST", "respond": "immediately"}, "credentials": {}, "settings": {}}


def flow(*steps):
    return {"engine_version": 1, "nodes": list(steps), "edges": [], "settings": {}}


def versions(db, workflow_id):
    return db.scalar(select(func.count()).select_from(WorkflowVersion).where(WorkflowVersion.workflow_id == workflow_id))


def test_uat_keeps_an_unfinished_workflow_and_production_wants_it_complete(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        saved = workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=1, definition=flow(hook("")))
        assert saved.number == 2 and [w.message for w in saved.warnings] == [definitions.REQUIRED]
        assert db.get(Workflow, ids["Invoices"]).uat_version.number == 2
        with pytest.raises(workflow_versions.DefinitionRefused) as refused:
            workflow_versions.save(db, mia, ids["Invoices"], target="production", base_version=2, definition=flow(hook("")))
        assert [(p.node_id, p.field) for p in refused.value.problems] == [("w", "path")]
        done = workflow_versions.save(db, mia, ids["Invoices"], target="production", base_version=2,
                              definition=flow(hook("orders")))
        assert done.number == 3 and db.get(Workflow, ids["Invoices"]).production_version.number == 3
    with database.session() as db:
        actions = list(db.scalars(select(AuditEvent.action).where(AuditEvent.target_id == str(ids["Invoices"]))
                                  .order_by(AuditEvent.id)))
        assert actions[-2:] == ["workflow.saved_to_uat", "workflow.saved_to_production"]


def test_the_same_content_again_is_no_new_version(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=1, definition=flow(TRIGGER))
        assert workflow_versions.save(db, mia, ids["Invoices"], target="production", base_version=2,
                              definition=flow(TRIGGER)).number == 2
        assert versions(db, ids["Invoices"]) == 2
        workflow = db.get(Workflow, ids["Invoices"])
        assert workflow.uat_version_id == workflow.production_version_id


def test_one_changed_to_true_is_a_new_version(database, world):  # noqa: F811
    """To Python they are the same: "Saved", no version, and the draft with the change gone; production went on sending 1."""
    people, ids = world

    def body(value):
        return flow({**TRIGGER, "id": "h", "name": "Call", "type": "httpRequest", "params": {
            "url": "https://example.com", "method": "POST", "body": {"active": value}}})

    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        for number, value in enumerate((1, True, 1, 1.5, 0, False), 2):
            assert workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=number - 1,
                                          definition=body(value)).number == number
            kept = db.get(Workflow, ids["Invoices"]).uat_version.definition["nodes"][0]["params"]["body"]["active"]
            assert kept is value or kept == value and type(kept) is type(value)
        assert workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=7, definition=body(False)).number == 7


def test_a_save_from_an_older_version_is_a_conflict(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        workflow_versions.save(db, db.get(User, people["owner"].id), ids["Invoices"], target="uat", base_version=1,
                       definition=flow(TRIGGER))
    with database.session() as db:
        with pytest.raises(workflow_versions.Conflict) as conflict:
            workflow_versions.save(db, db.get(User, people["mia"].id), ids["Invoices"], target="uat", base_version=1,
                           definition=flow(hook("x")))
        assert (conflict.value.newer, conflict.value.saved_by) == (2, "Olivia")
        assert versions(db, ids["Invoices"]) == 2


def test_a_webhook_path_is_unique_in_its_environment(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        olivia = db.get(User, people["owner"].id)
        workflow_versions.save(db, olivia, ids["Plan"], target="uat", base_version=1, definition=flow(hook("/orders/")))
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        with pytest.raises(workflow_versions.DefinitionRefused) as refused:
            workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=1, definition=flow(hook("orders")))
        assert refused.value.problems[0].message == workflow_versions.PATH_TAKEN_HIDDEN  # Plan is Olivia's, Mia does not see it
        workflow_versions.save(db, mia, ids["Invoices"], target="production", base_version=1, definition=flow(hook("orders")))
    with database.session() as db:
        olivia = db.get(User, people["owner"].id)
        with pytest.raises(workflow_versions.DefinitionRefused) as refused:
            workflow_versions.save(db, olivia, ids["Budget"], target="uat", base_version=1, definition=flow(hook("orders")))
        problem = refused.value.problems[0]
        assert (problem.node_id, problem.field, problem.message, problem.values) == \
            ("w", "path", workflow_versions.PATH_TAKEN, {"name": "Plan"})


def test_who_saves_and_who_reads(database, world):  # noqa: F811
    people, ids = world
    set_role(database, ids["finance"], people["otto"], "runner")
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        version, workflow = workflow_versions.latest(db, otto, ids["Invoices"])
        assert version.number == 1 and workflow.id == ids["Invoices"]
        assert workflow_versions.version(db, otto, ids["Invoices"], 1).number == 1
        with pytest.raises(NotFound):
            workflow_versions.version(db, otto, ids["Invoices"], 7)
        with pytest.raises(Forbidden):
            workflow_versions.save(db, otto, ids["Invoices"], target="uat", base_version=1, definition=flow(TRIGGER))
        with pytest.raises(NotFound):
            workflow_versions.latest(db, otto, ids["Plan"])


def test_the_api_of_saving(client):
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    path = f"/api/v1/workflows/{ids['Invoices']}"
    read = client.get(f"{path}/definition").json()
    assert (read["version"], read["uat_version"], read["production_version"]) == (1, 1, None)
    saved = client.post(f"{path}/save", json={"target": "uat", "base_version": 1, "definition": flow(hook(""))},
                        headers=API)
    assert saved.status_code == 200 and saved.json()["version"] == 2
    assert saved.json()["warnings"][0] == {"node_id": "w", "field": "path", "message": "Fill this in."}
    late = client.post(f"{path}/save", json={"target": "uat", "base_version": 1, "definition": flow(TRIGGER)},
                       headers=API)
    assert late.status_code == 409 and late.json()["error"] == "conflict" and late.json()["newer"] == 2
    assert late.json()["saved_by"] == "Mia"
    refused = client.post(f"{path}/save", json={"target": "production", "base_version": 2,
                                                "definition": flow(hook(""))}, headers=API)
    assert refused.status_code == 422 and refused.json()["problems"][0]["field"] == "path"
    assert client.get(f"{path}/versions/1").json()["definition"]["nodes"] == []


def test_a_workflow_gone_to_the_trash_meanwhile_gets_no_version(database, world, monkeypatch):  # noqa: F811
    """Review of plan 09, M8: the trash between the check and the lock is seen after the lock."""
    from flowyard import workflow_versions

    people, ids = world
    real = workflows.hold

    def trashed_first(db, workflow_id):
        with database.session() as other:
            workflows.delete(other, other.get(User, people["mia"].id), ids["Invoices"])
        return real(db, workflow_id)

    monkeypatch.setattr(workflows, "hold", trashed_first)
    with database.session() as db, pytest.raises(NotFound):
        workflow_versions.save(db, db.get(User, people["mia"].id), ids["Invoices"], target="uat", base_version=1,
                               definition=flow(TRIGGER))


def test_who_lost_the_role_while_the_code_was_checked_saves_nothing(database, world, monkeypatch):  # noqa: F811
    """The check of a save to production compiles code for seconds, with nothing of the database held."""
    people, ids = world
    real = definitions.check

    def checked(definition, **more):
        set_role(database, ids["finance"], people["mia"], "viewer")
        return real(definition, **more)

    monkeypatch.setattr(definitions, "check", checked)
    with database.session() as db, pytest.raises(Forbidden):
        workflow_versions.save(db, db.get(User, people["mia"].id), ids["Invoices"], target="production", base_version=1,
                               definition=flow(TRIGGER))
    with database.session() as db:
        assert versions(db, ids["Invoices"]) == 1


def test_the_module_of_saving_imports_on_its_own():
    """Review of plan 09, M1: no circle between flowyard.workflows and flowyard.workflow_versions."""
    import subprocess
    import sys

    result = subprocess.run([sys.executable, "-c", "import flowyard.workflow_versions"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-500:]


# --- the webhook paths (review of plan 09, I3) --------------------------------------------------------

def paths(db):
    from flowyard.models import WebhookPath

    return sorted((row.environment, row.path, row.workflow_id) for row in db.scalars(select(WebhookPath)))


def test_a_path_belongs_to_one_workflow_of_an_environment_until_it_lets_go(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        olivia, mia = db.get(User, people["owner"].id), db.get(User, people["mia"].id)
        workflow_versions.save(db, olivia, ids["Plan"], target="uat", base_version=1, definition=flow(hook("Orders/")))
        assert paths(db) == [("uat", "orders", ids["Plan"])]
        with pytest.raises(workflow_versions.DefinitionRefused):
            workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=1, definition=flow(hook("orders")))
        workflow_versions.save(db, olivia, ids["Plan"], target="uat", base_version=2, definition=flow(hook("other")))
        workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=1, definition=flow(hook("orders")))
        assert paths(db) == [("uat", "orders", ids["Invoices"]), ("uat", "other", ids["Plan"])]


def test_one_workflow_holds_a_path_once(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db, pytest.raises(workflow_versions.DefinitionRefused) as refused:
        workflow_versions.save(db, db.get(User, people["mia"].id), ids["Invoices"], target="uat", base_version=1,
                               definition=flow(hook("orders", "w1"), {**hook("orders", "w2"), "name": "Webhook 2"}))
    assert sorted(problem.node_id for problem in refused.value.problems) == ["w1", "w2"]
    assert refused.value.problems[0].message == workflow_versions.PATH_TWICE


def test_a_copy_takes_no_webhook_path(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=1, definition=flow(hook("orders")))
        copy = workflows.duplicate(db, mia, ids["Invoices"])
        copied = workflow_versions.latest(db, mia, copy.id)[0].definition
        assert [node["params"]["path"] for node in copied["nodes"]] == [""]
        workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=2,
                               definition=flow(hook("orders"), TRIGGER))


def test_a_path_stays_held_in_the_trash_and_goes_with_the_purge(database, world):  # noqa: F811
    from flowyard import trash

    people, ids = world
    with database.session() as db:
        mia, adam = db.get(User, people["mia"].id), db.get(User, people["admin"].id)
        workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=1, definition=flow(hook("orders")))
        workflows.delete(db, mia, ids["Invoices"])
        with pytest.raises(workflow_versions.DefinitionRefused):  # held for a restore
            workflow_versions.save(db, adam, ids["Budget"], target="uat", base_version=1, definition=flow(hook("orders")))
        trash.purge(db, adam, "workflow", ids["Invoices"])
        workflow_versions.save(db, adam, ids["Budget"], target="uat", base_version=1, definition=flow(hook("orders")))


def test_two_saves_of_one_path_at_once_leave_one(database, world):  # noqa: F811
    """Two workflows save the same path at the same moment: the unique index lets one through."""
    import threading

    people, ids = world
    outcome: list[str] = []

    def second() -> None:
        try:
            with database.session() as other:
                workflow_versions.save(other, other.get(User, people["mia"].id), ids["Invoices"], target="uat",
                                       base_version=1, definition=flow(hook("orders")))
                other.commit()
                outcome.append("saved")
        except workflow_versions.DefinitionRefused:
            outcome.append("refused")
        except Exception as error:  # the test shows what happened
            outcome.append(type(error).__name__)

    thread = threading.Thread(target=second)
    with database.session() as db:
        workflow_versions.save(db, db.get(User, people["owner"].id), ids["Plan"], target="uat", base_version=1,
                               definition=flow(hook("orders")))
        thread.start()
        thread.join(1)
        db.commit()
    thread.join(30)
    assert outcome == ["refused"], outcome
    with database.session() as db:
        assert paths(db) == [("uat", "orders", ids["Plan"])]


def test_a_turned_off_connection_is_saved_as_it_is(database, world):  # noqa: F811
    """Design of the editor, E7: the connection's state is part of the definition."""
    people, ids = world
    second = {**TRIGGER, "id": "s", "name": "Set fields", "type": "set", "position": [300, 0],
              "params": {"fields": [{"name": "x", "value": "1"}]}}
    definition = {**flow(TRIGGER, second), "edges": [{"from": "t", "output": "main", "to": "s", "input": "main", "disabled": True}]}
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        saved = workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=1, definition=definition)
        assert workflow_versions.latest(db, mia, ids["Invoices"])[0].definition["edges"][0]["disabled"] is True
        assert saved.number == 2


def test_a_save_from_the_editor_turns_its_environment_on(client):
    """The owner, 7. 12.: a workflow saved stands on, not off (it may be turned off after); an import does not turn on
    (it comes with steps to fill)."""
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    path = f"/api/v1/workflows/{ids['Invoices']}"
    with client.app.state.database.session() as db:
        assert db.get(Workflow, ids["Invoices"]).uat_active is False
    saved = client.post(f"{path}/save", json={"target": "uat", "base_version": 1, "definition": flow(TRIGGER)},
                        headers=API)
    assert saved.status_code == 200
    deployed = client.post(f"{path}/save", json={"target": "production", "base_version": 2,
                                                 "definition": flow(TRIGGER)}, headers=API)
    assert deployed.status_code == 200
    with client.app.state.database.session() as db:
        workflow = db.get(Workflow, ids["Invoices"])
        assert (workflow.uat_active, workflow.production_active) == (True, True)
        switched = db.scalars(select(AuditEvent).where(AuditEvent.action == "workflow.environment_switched")).all()
        assert [event.details for event in switched] == [{"uat": True}, {"production": True}]
    client.patch(f"{path}/switches", json={"uat": False}, headers=API)  # it may be turned off after
    with client.app.state.database.session() as db:
        assert db.get(Workflow, ids["Invoices"]).uat_active is False


def test_the_editor_is_told_which_credentials_a_save_would_take_off(client):
    """Plan 87 (the owner, 26. 12.): it asks the person, and then saves without them."""
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    made = flow(TRIGGER, {**TRIGGER, "id": "h", "name": "Call", "type": "httpRequest", "params": {"url": "https://api.example.com"},
                          "credentials": {"auth": 999_999}})
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/save", json={"target": "uat", "base_version": 1, "definition": made},
                         headers=API)
    assert answer.status_code == 422 and answer.json() == {"error": "credentials", "problems": [
        {"node_id": "h", "field": "auth", "message": "You may not use this credential.", "credential": None}]}


def test_a_save_keeps_an_environment_somebody_turned_off(client):
    """Review of plan 61, I4: production turned off on purpose (an incident) was turned on by the next save; a save
    turns on what nobody turned off by hand."""
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    path = f"/api/v1/workflows/{ids['Invoices']}"
    assert client.post(f"{path}/save", json={"target": "uat", "base_version": 1, "definition": flow(TRIGGER)},
                       headers=API).status_code == 200
    client.patch(f"{path}/switches", json={"uat": False}, headers=API)
    again = flow(TRIGGER, hook("orders"))
    assert client.post(f"{path}/save", json={"target": "uat", "base_version": 2, "definition": again},
                       headers=API).status_code == 200
    with client.app.state.database.session() as db:
        assert db.get(Workflow, ids["Invoices"]).uat_active is False
    client.patch(f"{path}/switches", json={"uat": True}, headers=API)
    client.patch(f"{path}/switches", json={"uat": False}, headers=API)
    client.patch(f"{path}/switches", json={"production": False}, headers=API)  # another environment, after
    with client.app.state.database.session() as db:
        db.execute(delete(AuditEvent))  # the audit log rotates (plan 88): what it said was all that told a save
    assert client.post(f"{path}/save", json={"target": "uat", "base_version": 3, "definition": flow(TRIGGER)},
                       headers=API).status_code == 200
    with client.app.state.database.session() as db:
        assert db.get(Workflow, ids["Invoices"]).uat_active is False


def test_a_version_keeps_the_name_and_notes_given_at_its_save(client):
    """The owner, 7. 12.: a save asks for the version's name and notes (what changed): kept with it, shown in its
    history; a save without them keeps none."""
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    path = f"/api/v1/workflows/{ids['Invoices']}"
    saved = client.post(f"{path}/save", json={"target": "uat", "base_version": 1, "definition": flow(TRIGGER),
                                              "title": "  Invoices by mail  ", "note": "Added: Manual trigger"},
                        headers=API)
    assert saved.status_code == 200
    history = client.get(f"{path}/versions").json()["versions"]
    assert (history[0]["number"], history[0]["title"], history[0]["note"]) == (2, "Invoices by mail", "Added: Manual trigger")
    assert (history[1]["title"], history[1]["note"]) == (None, None)
    assert client.post(f"{path}/save", json={"target": "uat", "base_version": 2, "definition": flow(TRIGGER),
                                             "title": "x" * 121}, headers=API).status_code == 422


def test_a_save_that_stays_on_a_version_keeps_its_name_and_notes(client):
    """Review of 7. 12.: Save to production of the content UAT has (no new version) renamed that version to the
    dialog's "Version N+1" and replaced its notes. A version's name and notes are those it was made with: a save that
    stays on it gives them only to a version that has none."""
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    path = f"/api/v1/workflows/{ids['Invoices']}"
    body = {"base_version": 1, "definition": flow(TRIGGER)}
    assert client.post(f"{path}/save", json={**body, "target": "uat", "title": "Fix login", "note": "Changed: Call"},
                       headers=API).status_code == 200
    assert client.post(f"{path}/save", json={**body, "base_version": 2, "target": "production", "title": "Version 3",
                                             "note": ""}, headers=API).status_code == 200
    newest = client.get(f"{path}/versions").json()["versions"][0]
    assert (newest["number"], newest["title"], newest["note"]) == (2, "Fix login", "Changed: Call")
    # the first save of a version without a name may still name it
    assert client.post(f"{path}/save", json={"base_version": 2, "definition": flow(hook("orders")), "target": "uat"},
                       headers=API).status_code == 200
    assert client.post(f"{path}/save", json={"base_version": 3, "definition": flow(hook("orders")),
                                             "target": "production", "title": "Orders"}, headers=API).status_code == 200
    assert client.get(f"{path}/versions").json()["versions"][0]["title"] == "Orders"


def test_a_version_s_name_and_notes_keep_no_control_characters(client):
    """Security review of 7. 12. (L3): a NUL in a version's name was a server error on PostgreSQL, other control
    characters were kept and shown to everybody. They go: a name keeps none, notes keep their line breaks."""
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    path = f"/api/v1/workflows/{ids['Invoices']}"
    assert client.post(f"{path}/save", json={"target": "uat", "base_version": 1, "definition": flow(TRIGGER),
                                             "title": "Fix\u0000 login\u0085\u001b", "note": "One\nTwo\u0000\tthree"},
                       headers=API).status_code == 200
    newest = client.get(f"{path}/versions").json()["versions"][0]
    assert (newest["title"], newest["note"]) == ("Fix login", "One\nTwo\tthree")
