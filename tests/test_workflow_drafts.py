# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner, 7. 12.: a workflow being worked on may be left without saving it to UAT or production; the editor
keeps what was changed as a draft of its own, one for each person, and brings it back when the workflow is opened
again. A save to UAT or production, or Discard, ends the draft."""
from __future__ import annotations

import pytest

from flowyard import workflow_drafts
from flowyard.projects import Invalid
from flowyard.roles import Forbidden
from tests._world import API, sign_in
from tests.test_saving import TRIGGER, flow, hook
from tests.test_workflow_roles import build_roles_world, grant, world  # noqa: F401 - the fixture


def test_a_draft_is_kept_for_its_maker_only_and_a_save_ends_it(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        assert workflow_drafts.get(db, people["mia"], ids["Invoices"]) is None
        workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1, definition=flow(hook("orders")))
        db.commit()
        kept = workflow_drafts.get(db, people["mia"], ids["Invoices"])
        assert kept.base_version == 1 and kept.definition["nodes"][0]["params"]["path"] == "orders"
        workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1, definition=flow(TRIGGER))  # again
        db.commit()
        assert workflow_drafts.get(db, people["mia"], ids["Invoices"]).definition["nodes"][0]["id"] == "t"
        assert workflow_drafts.get(db, people["owner"], ids["Invoices"]) is None  # never another's
    with database.session() as db:
        from flowyard import workflow_versions

        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=flow(TRIGGER))
        db.commit()
        assert workflow_drafts.get(db, people["mia"], ids["Invoices"]) is None


def test_who_may_not_edit_keeps_no_draft_and_a_draft_has_the_limits_of_a_save(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        viewer = people["otto"]
        grant(database, ids["Invoices"], "viewer", user=viewer)
        assert not workflow_drafts.may_draft(db, viewer, ids["Invoices"])
        with pytest.raises(Forbidden):
            workflow_drafts.put(db, viewer, ids["Invoices"], base_version=1, definition=flow(TRIGGER))
        with pytest.raises(Invalid):
            workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1, definition=["no", "flow"])
        with pytest.raises(Invalid):
            workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1,
                                definition={**flow(TRIGGER), "settings": {"x": "y" * (2 * 1024 * 1024)}})


def test_the_api_of_a_draft(client):
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    path = f"/api/v1/workflows/{ids['Invoices']}/draft"
    assert client.get(path).json() == {"draft": None}
    put = client.put(path, json={"base_version": 1, "definition": flow(hook("orders"))}, headers=API)
    assert put.status_code == 200
    found = client.get(path).json()["draft"]
    assert found["base_version"] == 1 and found["definition"]["nodes"][0]["id"] == "w" and found["updated_at"]
    assert client.delete(path, headers=API).status_code == 204
    assert client.get(path).json() == {"draft": None}


def test_a_draft_is_nobody_else_s_through_the_api(client):
    """The rights of the three routes of a draft (tests/test_rights_matrix.py leaves them here): who does not see the
    workflow is answered 404 by every one; who sees it but may not edit keeps none (403); an editor never sees another
    person's draft, and Discard drops only their own."""
    database = client.app.state.database
    people, ids = build_roles_world(database)
    path = f"/api/v1/workflows/{ids['Invoices']}/draft"
    sign_in(client, people["mia"])
    assert client.put(path, json={"base_version": 1, "definition": flow(hook("orders"))}, headers=API).status_code == 200
    sign_in(client, people["otto"])  # Invoices is not his
    assert client.get(path).status_code == 404
    assert client.put(path, json={"base_version": 1, "definition": flow(TRIGGER)}, headers=API).status_code == 404
    assert client.delete(path, headers=API).status_code == 404
    grant(database, ids["Invoices"], "viewer", user=people["otto"])
    assert client.get(path).json() == {"draft": None}
    assert client.put(path, json={"base_version": 1, "definition": flow(TRIGGER)}, headers=API).status_code == 403
    sign_in(client, people["admin"])  # may edit every workflow
    assert client.get(path).json() == {"draft": None}  # mia's stays hers
    assert client.delete(path, headers=API).status_code == 204
    sign_in(client, people["mia"])
    assert client.get(path).json()["draft"]["definition"]["nodes"][0]["id"] == "w"


@pytest.mark.parametrize("base", [0, 2 ** 31, 9999999999])
def test_a_draft_s_version_is_a_version_number(client, base):
    """Review of 7. 12.: a base version past PostgreSQL's integer was a server error: refused as any wrong field."""
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    answer = client.put(f"/api/v1/workflows/{ids['Invoices']}/draft",
                        json={"base_version": base, "definition": flow(TRIGGER)}, headers=API)
    assert answer.status_code == 422


def test_two_keeps_at_once_end_with_one_draft(database, world, monkeypatch):  # noqa: F811
    """Security review of 7. 12.: two PUTs of one person at once both found no draft and the second insert was a
    server error (the unique key). The one that comes second replaces what the first made."""
    people, ids = world
    with database.session() as db:
        workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1, definition=flow(TRIGGER))
        db.commit()
    real_get = workflow_drafts.get
    monkeypatch.setattr(workflow_drafts, "get", lambda *args: None)  # it read before the other one wrote
    with database.session() as db:
        workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1, definition=flow(hook("orders")))
        db.commit()
    monkeypatch.setattr(workflow_drafts, "get", real_get)
    with database.session() as db:
        assert workflow_drafts.get(db, people["mia"], ids["Invoices"]).definition["nodes"][0]["id"] == "w"
