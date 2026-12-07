# SPDX-License-Identifier: AGPL-3.0-or-later
"""Permissions on the pages (design of roles and workflow permissions, W4): a button Permissions on
the page of a project and of a workflow; on the workflow's, two lists - its project's members (read
only) and those granted this workflow alone, whom an owner of the workflow adds, changes and takes
away, back on the page with a toast. Somebody granted a workflow alone sees its project as a name,
never as a link to a page they cannot open.

The world is that of tests/test_workflow_roles.py: Finance (Invoices, Budget) with Olivia and Mia
as owners, Otto a member without a role there, and the group Auditors."""
from __future__ import annotations

import pytest

from tests._world import sign_in
from tests.test_forms import Page
from tests.test_settings_users import assert_dialogs_sound, open_dialogs, page_of, post, redirected, text_of
from tests.test_workflow_roles import build_roles_world, grant


@pytest.fixture
def world(client):
    return build_roles_world(client.app.state.database)


def flow_page(client, person, workflow_id) -> Page:
    """The workflow with its dialog Permissions as its own address draws it: with the choice of Add."""
    sign_in(client, person)
    return page_of(client, f"/workflows/{workflow_id}?permissions=1")


def names_in(page: Page, list_id: str) -> list[str]:
    box = page.by_id(list_id)
    return [text_of(e) for e in page.find(cls="member-name") if box is not None and e.inside(id=list_id) is not None]


def test_both_pages_have_a_button_permissions(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    project = page_of(client, f"/projects/{ids['finance']}")
    assert [text_of(b) for b in project.find("button", data_dialog="members") if b.inside(**{"class": "page-actions"})] == \
        ["Permissions"]
    assert text_of(project.by_id("members-title")) == "Permissions of “Finance”"
    flow = page_of(client, f"/workflows/{ids['Invoices']}")
    assert [text_of(b) for b in flow.find("button", data_dialog="permissions") if b.inside(**{"class": "page-actions"})] == \
        ["Permissions"]
    assert "reveal" in flow.by_id("permissions").classes()  # also without JavaScript
    assert_dialogs_sound(flow, "the workflow's page")


def test_the_dialog_holds_the_project_and_the_workflow_s_own(client, world):
    people, ids = world
    grant(client.app.state.database, ids["Invoices"], "runner", user=people["otto"])
    page = flow_page(client, people["mia"], ids["Invoices"])
    assert names_in(page, "permissions-from-project") == ["Mia", "Olivia"]
    assert not page.find("select", name="role") or all(
        s.inside(id="permissions-from-project") is None for s in page.find("select", name="role"))
    assert page.find("a", href=f"/projects/{ids['finance']}#members")  # its owner changes those there
    assert names_in(page, "permissions-workflow") == ["Otto"]
    assert page.find("form", action=f"/workflows/{ids['Invoices']}/members")
    otto = flow_page(client, people["otto"], ids["Invoices"])
    assert names_in(otto, "permissions-from-project") == []  # he does not see the project
    assert names_in(otto, "permissions-workflow") == ["Otto"]
    assert not otto.find("form", action=f"/workflows/{ids['Invoices']}/members")
    assert not [s for s in otto.find("select", name="role") if s.inside(id="permissions-workflow") is not None]


def test_adding_changing_and_taking_away_come_back_with_a_toast(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    here = f"/workflows/{ids['Invoices']}"
    response = post(client, f"{here}/members", {"member": f"user-{people['otto'].id}", "role": "runner"}, page=here)
    assert redirected(response, f"{here}?permissions=1&saved=workflow_member_added#permissions")
    member = page_of(client, here).find("form", cls="member-role")[0].attrs["action"].rsplit("/", 1)[1]
    assert redirected(post(client, f"{here}/members/{member}", {"role": "editor"}, page=here),
                      f"{here}?permissions=1&saved=workflow_member_role_changed#permissions")
    assert redirected(post(client, f"{here}/members/{member}", {"role": "editor"}, page=here),
                      f"{here}?permissions=1&saved=nothing_changed#permissions")
    assert redirected(post(client, f"{here}/members/{member}/remove", page=here),
                      f"{here}?permissions=1&saved=workflow_member_removed#permissions")
    assert names_in(page_of(client, here), "permissions-workflow") == []


def test_a_refused_addition_opens_the_dialog_at_its_field(client, world):
    people, ids = world
    grant(client.app.state.database, ids["Invoices"], "runner", user=people["otto"])
    sign_in(client, people["mia"])
    here = f"/workflows/{ids['Invoices']}"
    response = post(client, f"{here}/members", {"member": f"user-{people['otto'].id}", "role": "viewer"}, page=here)
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == ["permissions"]
    assert "Already has this workflow." in page.described_by(page.by_id("field-member"))


def test_a_workflow_granted_alone_shows_its_project_as_a_name(client, world):
    people, ids = world
    grant(client.app.state.database, ids["Invoices"], "owner", user=people["otto"])
    page = flow_page(client, people["otto"], ids["Invoices"])
    assert not page.find("a", href=f"/projects/{ids['finance']}")
    assert "Finance" in text_of(page.find(cls="workflow-where")[0])
    overview = page_of(client, "/")
    assert not overview.find("a", href=f"/projects/{ids['finance']}")
    assert "Finance" in text_of(overview.find("li", cls="workflow-row")[0]) or \
        any("Finance" in text_of(row) for row in overview.find("li", cls="workflow-row"))
    # Deleting it from its page goes to the overview: the project's page is not his to open.
    response = post(client, f"/workflows/{ids['Invoices']}/delete", page=f"/workflows/{ids['Invoices']}")
    assert redirected(response, "/?saved=workflow_deleted")


def test_moving_a_workflow_granted_alone_starts_from_no_project(client, world):
    """Review of plan 08, M4: its project is not among the choices, so the dialog does not pretend
    the first choice is where it is: "Choose a project…", required, until one picks."""
    people, ids = world
    grant(client.app.state.database, ids["Invoices"], "owner", user=people["otto"])
    page = flow_page(client, people["otto"], ids["Invoices"])
    select = page.by_id("field-project_id")
    options = [(o.attrs.get("value"), text_of(o), "selected" in o.attrs) for o in page.find("option")
               if o.inside("select") is select]
    assert options[0] == ("", "Choose a project…", True) and "required" in select.attrs
    sign_in(client, people["mia"])
    own = page_of(client, f"/workflows/{ids['Invoices']}")
    choices = [o.attrs.get("value") for o in own.find("option") if o.inside("select") is own.by_id("field-project_id")]
    assert "" not in choices and str(ids["finance"]) in choices  # where it is, chosen as before


def test_an_admin_is_told_and_the_roles_say_what_a_move_takes(client, world):
    """Review of plan 08, M7 and M5: an admin of the instance who owns nothing of it manages a
    workflow as an admin, and the page says so (W1); the roles' hint says that moving a workflow
    takes it away from its project's members."""
    people, ids = world
    adam = flow_page(client, people["admin"], ids["Invoices"])
    note = "You manage this workflow as an admin."
    assert note in text_of(adam.by_id("permissions"))
    assert "Moving it to another project takes it away from its project's members." in text_of(adam.by_id("permissions"))
    assert note not in text_of(flow_page(client, people["mia"], ids["Invoices"]).by_id("permissions"))


def test_the_plain_page_links_to_the_choice_of_who_gets_it(client, world):
    """Left in TODO.md: the choice of every account and group only on the dialog's own address."""
    people, ids = world
    sign_in(client, people["owner"])
    page = page_of(client, f"/workflows/{ids['Invoices']}")
    assert page.by_id("field-member") is None
    assert [a.attrs["href"] for a in page.find("a") if "data-choices" in a.attrs] == \
        [f"/workflows/{ids['Invoices']}?permissions=1#permissions"]
