# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who else may use a workflow (design of roles and workflow permissions, W3): an owner of the
workflow - by a grant, through its project, or an admin of the instance - adds people and groups
with a role, changes the role and takes them away; whoever sees the workflow reads the list. As
in a project's members, a disabled account is there only for an admin of the instance (R16).

The world is that of tests/test_workflow_roles.py: Finance (Invoices, Budget) with Mia as an owner,
Otto a member without a role there, and the group Auditors."""
from __future__ import annotations

import pytest

from flowyard import projects, workflow_members, workflows
from flowyard.models import User
from flowyard.roles import Forbidden
from tests._world import API, events_after, last_event, set_role, sign_in
from tests.test_workflow_roles import grant, world  # noqa: F401 - the fixture

ALREADY = "Already has this workflow."
UNKNOWN = "This user or group does not exist."


def listed(db, viewer, workflow_id) -> list[tuple[str, str, str]]:
    return [(member.kind, member.name, member.role) for member in workflow_members.list(db, viewer, workflow_id)]


def test_an_owner_adds_changes_and_takes_away(database, world):  # noqa: F811
    people, ids = world
    last = last_event(database)
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        otto = workflow_members.add(db, mia, ids["Invoices"], user_id=people["otto"].id, role="runner")
        auditors = workflow_members.add(db, mia, ids["Invoices"], group_id=ids["auditors"], role="viewer")
        assert listed(db, mia, ids["Invoices"]) == [("user", "Otto", "runner"), ("group", "Auditors", "viewer")]
        assert workflow_members.change_role(db, mia, ids["Invoices"], otto.id, "editor").role == "editor"
        workflow_members.remove(db, mia, ids["Invoices"], auditors.id)
        assert listed(db, mia, ids["Invoices"]) == [("user", "Otto", "editor")]
    assert [(action, target_type, target_id) for action, _actor, target_type, target_id, _details, _ip
            in events_after(database, last)] == [
        ("workflow.member_added", "workflow", str(ids["Invoices"])),
        ("workflow.member_added", "workflow", str(ids["Invoices"])),
        ("workflow.member_role_changed", "workflow", str(ids["Invoices"])),
        ("workflow.member_removed", "workflow", str(ids["Invoices"]))]


def test_an_owner_by_a_grant_manages_it_and_an_editor_nobody(database, world):  # noqa: F811
    people, ids = world
    grant(database, ids["Invoices"], "owner", user=people["otto"])
    set_role(database, ids["finance"], people["admin"], "editor")  # an admin is an owner anyway
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        workflow_members.add(db, otto, ids["Invoices"], group_id=ids["auditors"], role="viewer")
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        with pytest.raises(Forbidden):
            workflow_members.add(db, otto, ids["Budget"], group_id=ids["auditors"], role="viewer")
        with pytest.raises(projects.NotFound):  # the list of a workflow he does not see
            workflow_members.list(db, db.get(User, people["mia"].id), ids["Plan"])


def test_the_same_one_twice_and_unknown_ones_are_refused_at_their_field(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        workflow_members.add(db, mia, ids["Invoices"], user_id=people["otto"].id, role="runner")
        for kwargs, field, message in (({"user_id": people["otto"].id}, "user_id", ALREADY),
                                       ({"user_id": 999999}, "user_id", UNKNOWN),
                                       ({"group_id": 999999}, "group_id", UNKNOWN), ({}, "user_id", None)):
            with pytest.raises(projects.Invalid) as refused:
                workflow_members.add(db, mia, ids["Invoices"], role="runner", **kwargs)
            assert refused.value.problems[0].field == field
            assert message is None or refused.value.problems[0].message == message
        with pytest.raises(projects.Invalid) as refused:
            workflow_members.add(db, mia, ids["Invoices"], group_id=ids["auditors"], role="boss")
        assert refused.value.problems[0].field == "role"


def test_a_disabled_account_only_an_admin_reads(database, world):  # noqa: F811
    people, ids = world
    grant(database, ids["Invoices"], "runner", user=people["otto"])
    with database.session() as db:
        db.get(User, people["otto"].id).disabled = True
    with database.session() as db:
        mia, adam = db.get(User, people["mia"].id), db.get(User, people["admin"].id)
        assert listed(db, mia, ids["Invoices"]) == []
        assert [member.disabled for member in workflow_members.list(db, adam, ids["Invoices"])] == [True]
        with pytest.raises(projects.Invalid) as refused:
            workflow_members.add(db, mia, ids["Budget"], user_id=people["otto"].id, role="viewer")
        assert refused.value.problems[0].message == UNKNOWN


def test_a_workflow_in_the_trash_takes_nobody(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        workflows.delete(db, mia, ids["Invoices"])
        with pytest.raises(projects.NotFound):
            workflow_members.add(db, mia, ids["Invoices"], user_id=people["otto"].id, role="runner")


def test_the_api_of_a_workflow_s_members(client):
    from tests.test_workflow_roles import build_roles_world

    people, ids = build_roles_world(client.app.state.database)
    path = f"/api/v1/workflows/{ids['Invoices']}/members"
    sign_in(client, people["mia"])
    added = client.post(path, json={"user_id": people["otto"].id, "role": "runner"}, headers=API)
    assert added.status_code == 201 and added.json()["role"] == "runner"
    member_id = added.json()["id"]
    assert [item["name"] for item in client.get(path).json()["items"]] == ["Otto"]
    assert client.patch(f"{path}/{member_id}", json={"role": "editor"}, headers=API).json()["role"] == "editor"
    sign_in(client, people["otto"])
    assert client.get(f"/api/v1/workflows/{ids['Budget']}/members").status_code == 404
    assert client.post(path, json={"group_id": ids["auditors"], "role": "viewer"}, headers=API).status_code == 403
    sign_in(client, people["mia"])
    assert client.delete(f"{path}/{member_id}", headers=API).status_code == 204
    assert client.get(path).json()["items"] == []
