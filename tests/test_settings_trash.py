# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Trash (design of the trash, T4-T7): what was deleted, with who did it, when, and when
it goes for good; Restore and Delete for good; how many days it stays. Owners and admins only.

The people are those of tests/test_settings_users.py: Olivia (owner), Adam (admin), Mia (member);
Finance (team, Invoices) and Mia's personal project (Notes)."""
from __future__ import annotations

import pytest

from flowyard import projects, trash, workflows
from flowyard.models import User, Workflow
from tests._world import sign_in
from tests.test_settings_users import build_settings_world, page_of, post, redirected, text_of


@pytest.fixture
def world(client):
    people, ids = build_settings_world(client.app.state.database)
    with client.app.state.database.session() as db:
        workflows.delete(db, db.get(User, people["mia"].id), ids["Notes"])
        db.commit()
    return people, ids


def rows(page) -> list[str]:
    return [text_of(row) for row in page.find("tr", cls="trash-row")]


@pytest.mark.parametrize("who", ["owner", "admin"])
def test_owners_and_admins_see_the_trash(client, world, who):
    people, _ids = world
    sign_in(client, people[who])
    page = page_of(client, "/settings?section=trash")
    assert [text_of(tab) for tab in page.find("a", href="/settings?section=trash") if "chip" not in tab.classes()] == \
        ["Trash"]
    listed = rows(page)
    assert len(listed) == 1 and "Notes" in listed[0] and "Mia" in listed[0]


def test_a_member_sees_no_trash(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    assert client.get("/settings?section=trash").status_code == 403


def test_restore_brings_it_back(client, world):
    people, ids = world
    sign_in(client, people["admin"])
    assert redirected(post(client, f"/settings/trash/workflow/{ids['Notes']}/restore"),
                      "/settings?section=trash&saved=trash_restored")
    with client.app.state.database.session() as db:
        assert db.get(Workflow, ids["Notes"]).deleted_at is None
    assert rows(page_of(client, "/settings?section=trash")) == []
    assert "The trash is empty." in text_of(page_of(client, "/settings?section=trash").find("main")[0])


def test_a_refused_restore_says_why(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        olivia = db.get(User, people["owner"].id)
        workflows.delete(db, olivia, ids["Invoices"])
        projects.delete(db, olivia, ids["finance"])
        db.commit()
    sign_in(client, people["owner"])
    response = post(client, f"/settings/trash/workflow/{ids['Invoices']}/restore")
    assert response.status_code == 422 and trash.PROJECT_FIRST in response.text


def test_delete_for_good(client, world):
    people, ids = world
    sign_in(client, people["owner"])
    assert redirected(post(client, f"/settings/trash/workflow/{ids['Notes']}/purge"),
                      "/settings?section=trash&saved=trash_purged")
    with client.app.state.database.session() as db:
        assert db.get(Workflow, ids["Notes"]) is None
    assert post(client, f"/settings/trash/workflow/{ids['Notes']}/purge").status_code == 404


@pytest.mark.parametrize("kind", ["nothing", "user"])
def test_only_workflows_and_projects(client, world, kind):
    people, ids = world
    sign_in(client, people["owner"])
    assert post(client, f"/settings/trash/{kind}/{ids['Notes']}/restore").status_code == 404


def test_the_days_in_the_trash(client, world):
    people, _ids = world
    sign_in(client, people["admin"])
    assert redirected(post(client, "/settings/trash/retention", {"retention_days": "14"}),
                      "/settings?section=trash&saved=trash_retention_saved")
    with client.app.state.database.session() as db:
        assert trash.retention_days(db) == 14
    refused = post(client, "/settings/trash/retention", {"retention_days": "0"})
    assert refused.status_code == 422 and 'id="field-retention_days-error"' in refused.text


def test_every_write_needs_the_form_token(client, world):
    people, ids = world
    sign_in(client, people["owner"])
    for path in (f"/settings/trash/workflow/{ids['Notes']}/restore", f"/settings/trash/workflow/{ids['Notes']}/purge",
                 "/settings/trash/retention"):
        assert client.post(path, data={}).status_code == 403, path
