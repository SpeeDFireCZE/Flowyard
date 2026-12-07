# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page of one workflow (/workflows/{id}) and every change of a workflow from the pages: new,
details and tags, duplicate, move and delete. Each is a POST form with its CSRF token that goes
back to its page with a toast and records its audit event; a refused one shows its problems at
the fields; a workflow one may not see, or one deleted meanwhile, is the 404 page, never 500, and
a change the role in the project does not allow is the 403 page.

The people and workflows are those of tests/_world.py (see tests/test_overview_pages.py)."""
from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from flowyard import projects, workflows
from flowyard.models import ProjectMember, Workflow
from tests._world import build, delete_meanwhile, events_after, last_event, set_role, sign_in, stored_workflow
from tests.conftest import form_token
from tests.test_forms import Page
from tests.test_no_inline_js import inline_problems
from tests.test_overview_pages import options_of, row_names, selected, texts, use_language

# Without a built editor (the tests' default, tests/conftest.py) the card says so (design of the editor, E1).
CANVAS_SENTENCE = "The editor is not built on this server."


@pytest.fixture
def world(client):
    return build(client.app.state.database)


def page_of(client, path: str, status: int = 200) -> Page:
    response = client.get(path)
    assert response.status_code == status, (path, response.status_code)
    return Page(response.text)


def post(client, path: str, data: dict | None = None):
    return client.post(path, data={"csrf_token": form_token(client, "/"), **(data or {})})


# --- the page of a workflow ---------------------------------------------------------------------

def test_the_page_of_a_workflow_shows_its_details_versions_and_an_empty_canvas(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    page = page_of(client, f"/workflows/{ids['Invoices']}")
    assert texts(page.find("h1")) == ["Invoices"]
    assert texts(page.find("a", cls="project-chip", href=f"/projects/{ids['finance']}")) == ["Finance"]
    assert texts(page.find(cls="env-pill")) == ["UAT v1 · off", "Production: not deployed"]
    form = page.find("form", action=f"/workflows/{ids['Invoices']}")
    assert len(form) == 1 and form[0].attrs.get("method") == "post"
    assert page.by_id("field-name").attrs.get("value") == "Invoices"
    assert page.field_named("description").tag == "textarea"
    assert page.field_named("tags").attrs.get("value") == "money, shared"
    assert "Save details" in texts(page.find("button", cls="primary", type="submit"))
    headings = texts(page.find("h2"))
    for heading in ("Details", "Versions"):
        assert heading in headings
    facts = " ".join(texts(page.find("dl", cls="facts")))
    for fact in ("UAT", "Version 1", "Production", "Not deployed", "Created", "Updated", "just now, Mia"):
        assert fact in facts, fact
    assert texts(page.find(cls="canvas-note")) == [CANVAS_SENTENCE]
    page.assert_in_page_links_land()


def test_the_page_of_a_workflow_offers_duplicate_move_and_delete(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    page = page_of(client, f"/workflows/{ids['Invoices']}")
    assert page.find("form", action=f"/workflows/{ids['Invoices']}/duplicate")
    # Move and delete open dialogs; without JavaScript the links in <noscript> show them as cards.
    assert texts(page.find("button", data_dialog="move")) == ["Move to project…"]
    assert texts(page.find("button", data_dialog="delete")) == ["Delete…"]
    assert texts(page.find("a", href="#move")) == ["Move to project…"]
    assert texts(page.find("a", href="#delete")) == ["Delete…"]
    move = page.by_id("move")
    assert move is not None and move.tag == "dialog" and "reveal" in move.classes()
    assert texts(page.find("h2", id="move-title")) == ["Move “Invoices” to a project"]
    assert page.find("form", action=f"/workflows/{ids['Invoices']}/move")[0].inside("dialog") is move
    assert options_of(page, "project_id") == [(str(ids["mia"]), "Personal"), (str(ids["finance"]), "Finance")]
    assert selected(page, "project_id") == str(ids["finance"])
    delete = page.by_id("delete")
    assert delete is not None and delete.tag == "dialog" and "reveal" in delete.classes()
    assert texts(page.find("h2", id="delete-title")) == ["Delete the workflow “Invoices”?"]
    assert "It goes to the trash, switched off. An admin of the instance can restore it from there for a while." in " ".join(delete.text.split())
    assert page.find("form", action=f"/workflows/{ids['Invoices']}/delete")[0].inside("dialog") is delete
    assert texts(page.find("button", cls="danger")) == ["Delete workflow"]
    # From its own page the answers go to the workflow (move) and to its project (delete).
    assert not [e for e in page.find("input", name="next") if e.inside("dialog") is not None]


@pytest.mark.parametrize("role", ["viewer", "runner"])
def test_below_editor_the_page_of_a_workflow_only_shows_it(client, world, role):
    """R4, R5: a viewer and a runner read the details, but get no Duplicate, Move, Delete or Save
    details, not even as a dialog or a form; only Permissions, to read (W4)."""
    people, ids = world
    set_role(client.app.state.database, ids["finance"], people["mia"], role)
    sign_in(client, people["mia"])
    page = page_of(client, f"/workflows/{ids['Invoices']}")
    assert texts(page.find("h1")) == ["Invoices"]
    # A runner runs it (design of runs, B3); the filter of its runs is a GET form of the page itself.
    changes = [form.attrs.get("action") for form in page.find("form")
               if (form.attrs.get("action") or "").startswith("/workflows") and form.attrs.get("method") == "post"]
    assert changes == ([f"/workflows/{ids['Invoices']}/runs"] if role == "runner" else [])
    assert not page.find(data_dialog="move") and not page.find(data_dialog="delete")
    # Export: a download for whoever sees it (plan 58: a GET form, nothing changes)
    assert [dialog.attrs.get("id") for dialog in page.find("dialog")] == \
        ["export"] + (["run-result"] if role == "runner" else []) + ["runs-window", "permissions"]  # Run, Runs (28b, 28c)
    assert not page.find("a", href="#move") and not page.find("a", href="#delete")
    assert not [field for field in page.elements if field.tag in ("input", "textarea", "select")
                and field.attrs.get("name") in ("name", "description", "tags")]
    facts = " ".join(texts(page.find("dl", cls="facts")))
    for fact in ("Description", "No description", "Tags", "money, shared", "UAT", "Version 1"):
        assert fact in facts, fact
    # The canvas does not tell a reader what only an editor may do.
    assert texts(page.find(cls="canvas-note")) == [CANVAS_SENTENCE]
    with client.app.state.database.session() as db:
        workflows.update(db, people["owner"], ids["Invoices"], name="Invoices", description="Paid by the 5th",
                         tags=[])
    facts = " ".join(texts(page_of(client, f"/workflows/{ids['Invoices']}").find("dl", cls="facts")))
    assert "Paid by the 5th" in facts and "TagsNo tags" in facts


def test_an_owner_moves_only_to_projects_where_they_edit(client, world):
    people, ids = world
    database = client.app.state.database
    with database.session() as db:
        legal = projects.create_team(db, people["owner"], name="Legal", color="#f07a7a", description="").id
        ops = projects.create_team(db, people["owner"], name="Ops", color="#5fd0ae", description="").id
    set_role(database, ids["finance"], people["mia"], "owner")
    set_role(database, legal, people["mia"], "viewer")
    set_role(database, ops, people["mia"], "owner")
    sign_in(client, people["mia"])
    page = page_of(client, f"/workflows/{ids['Invoices']}")
    assert page.find("form", action=f"/workflows/{ids['Invoices']}/duplicate")
    assert options_of(page, "project_id") == [(str(ids["mia"]), "Personal"), (str(ids["finance"]), "Finance"),
                                              (str(ops), "Ops")]


@pytest.mark.parametrize("language", ["en", "cs"])
def test_the_page_of_a_workflow_in_both_languages(client, world, language):
    people, ids = world
    sign_in(client, people["mia"])
    use_language(client, language)
    response = client.get(f"/workflows/{ids['Notes']}")
    assert response.status_code == 200 and inline_problems(response.text) == []
    page = Page(response.text)
    assert texts(page.find(cls="canvas-note")) == [
        "Editor na tomhle serveru není sestavený." if language == "cs" else CANVAS_SENTENCE]


@pytest.mark.parametrize(("person", "workflow"), [("otto", "Invoices"), ("otto", "Notes"), ("mia", "List"),
                                                  ("mia", "Plan")])
def test_a_workflow_one_may_not_see_is_the_404_page(client, world, person, workflow):
    people, ids = world
    sign_in(client, people[person])
    page = page_of(client, f"/workflows/{ids[workflow]}", 404)
    assert page.find("div", cls="sidebar") and texts(page.find("h1")) == ["Page not found"]


@pytest.mark.parametrize("path", ["/workflows/999999", "/workflows/0", "/workflows/99999999999"])
def test_a_workflow_that_does_not_exist_is_the_404_page(client, world, path):
    people, _ids = world
    sign_in(client, people["mia"])
    page_of(client, path, 404)


def test_an_admin_opens_a_workflow_of_another_persons_personal_project(client, world):
    people, ids = world
    sign_in(client, people["owner"])
    page = page_of(client, f"/workflows/{ids['Notes']}")
    assert texts(page.find("a", cls="project-chip")) == ["Personal: Mia"]
    # The move offers the default projects and the workflow's own, which is not among them.
    assert [value for value, _text in options_of(page, "project_id")] == [str(ids["owner"]), str(ids["finance"]),
                                                                          str(ids["mia"])]
    assert selected(page, "project_id") == str(ids["mia"])


# --- new workflow -------------------------------------------------------------------------------

def test_a_new_workflow_goes_back_to_its_list_with_a_toast(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    response = post(client, "/workflows", {"name": " Reminders ", "project_id": str(ids["finance"]),
                                           "next": "/?q=re&sort=name"})
    assert response.status_code == 303
    assert response.headers["location"] == "/?q=re&sort=name&saved=workflow_created"
    with database.session() as db:
        created = db.scalar(select(Workflow).where(Workflow.name == "Reminders"))
        assert created.project_id == ids["finance"] and created.created_by == people["mia"].id
    assert [(e[0], e[1], e[3]) for e in events_after(database, before)] == [
        ("workflow.created", people["mia"].id, str(created.id))]
    page = page_of(client, response.headers["location"])
    assert "Workflow created." in page.toasts()[0].text and "Reminders" in row_names(page)


def test_a_new_workflow_without_a_project_goes_to_the_personal_one(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    response = post(client, "/workflows", {"name": "Mine", "project_id": "", "next": f"/projects/{ids['mia']}"})
    assert response.headers["location"] == f"/projects/{ids['mia']}?saved=workflow_created"
    with client.app.state.database.session() as db:
        assert db.scalar(select(Workflow.project_id).where(Workflow.name == "Mine")) == ids["mia"]


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example", "", "/\\evil"])
def test_a_new_workflow_never_goes_to_another_site(client, world, target):
    people, ids = world
    sign_in(client, people["mia"])
    response = post(client, "/workflows", {"name": "Safe", "project_id": str(ids["mia"]), "next": target})
    assert response.headers["location"] == "/?saved=workflow_created"


@pytest.mark.parametrize(("name", "message"), [("  ", "Enter a name."),
                                               ("x" * 201, "The name can have at most 200 characters.")])
def test_a_refused_new_workflow_shows_the_problem_on_the_overview(client, world, name, message):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    response = post(client, "/workflows", {"name": name, "project_id": str(ids["finance"]), "next": "/?tag=money"})
    assert response.status_code == 422
    page = Page(response.text)
    assert texts(page.find("h1")) == ["Overview"]
    assert row_names(page) == ["Invoices"]  # the list as it was asked for
    assert "is-open" in page.by_id("new").classes() and page.by_id("new").tag == "dialog"
    field = page.by_id("field-name")
    assert field.attrs.get("aria-invalid") == "true" and message in page.described_by(field)
    assert field.inside("dialog") is page.by_id("new")
    assert selected(page, "project_id", "field-project_id") == str(ids["finance"])  # the typed choice comes back
    page.assert_in_page_links_land()
    assert events_after(database, before) == [] and inline_problems(response.text) == []


def test_a_refused_new_workflow_on_a_project_page_shows_that_page(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    response = post(client, "/workflows", {"name": "", "project_id": str(ids["finance"]),
                                           "next": f"/projects/{ids['finance']}"})
    assert response.status_code == 422
    page = Page(response.text)
    assert texts(page.find("h1")) == ["Finance"] and "is-open" in page.by_id("new").classes()
    # The panel's theme switch comes back to the project page, not to an address that only takes POST.
    assert f"/projects/{ids['finance']}" in [e.attrs.get("value") for e in page.find("input", name="next")]


@pytest.mark.parametrize("role", ["viewer", "runner", "hidden"])
def test_a_refused_new_workflow_from_a_page_without_the_form_shows_the_overview(client, world, role):
    """A forged post: a viewer of Finance (or who does not see it) sends a nameless workflow for
    their own project with Finance's page as next. That page has no form New workflow, so the
    overview, whose form is always there, comes back with the problem at its field."""
    people, ids = world
    database = client.app.state.database
    if role == "hidden":
        with database.session() as db:
            db.execute(delete(ProjectMember).where(ProjectMember.project_id == ids["finance"],
                                                   ProjectMember.user_id == people["mia"].id))
    else:
        set_role(database, ids["finance"], people["mia"], role)
    sign_in(client, people["mia"])
    response = post(client, "/workflows", {"name": "", "project_id": str(ids["mia"]),
                                           "next": f"/projects/{ids['finance']}"})
    assert response.status_code == 422
    page = Page(response.text)
    assert texts(page.find("h1")) == ["Overview"] and "is-open" in page.by_id("new").classes()
    field = page.by_id("field-name")
    assert field.attrs.get("aria-invalid") == "true" and "Enter a name." in page.described_by(field)
    page.assert_in_page_links_land()


@pytest.mark.parametrize("target", ["{finance}", "nonsense", "-1", "999999"])
def test_a_new_workflow_in_a_project_one_may_not_see_is_the_404_page(client, world, target):
    """Not the personal project instead: a project that is no number names no project."""
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["otto"])
    before = last_event(database)
    response = post(client, "/workflows", {"name": "Sneaky", "project_id": target.format(**ids), "next": "/"})
    assert response.status_code == 404
    assert events_after(database, before) == []


# --- details, tags, duplicate, move, delete ----------------------------------------------------

def test_saving_the_details_and_tags(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    response = post(client, f"/workflows/{ids['Invoices']}", {"name": "Bills", "description": "Monthly\nand more",
                                                              "tags": "money, Slack , ,slack"})
    assert (response.status_code, response.headers["location"]) == (303,
                                                                     f"/workflows/{ids['Invoices']}?saved=workflow_saved")
    assert stored_workflow(database, ids["Invoices"]) == ("Bills", ids["finance"], "Monthly\nand more",
                                                          ["money", "Slack"])
    assert [e[0] for e in events_after(database, before)] == ["workflow.renamed", "workflow.updated"]
    page = page_of(client, response.headers["location"])
    assert "Workflow saved." in page.toasts()[0].text
    assert page.field_named("tags").attrs.get("value") == "money, Slack"
    before = last_event(database)
    again = post(client, f"/workflows/{ids['Invoices']}", {"name": "Bills", "description": "Monthly\r\nand more",
                                                           "tags": "Slack, MONEY"})
    assert again.status_code == 303 and events_after(database, before) == []  # nothing changed, nothing recorded
    assert again.headers["location"] == f"/workflows/{ids['Invoices']}?saved=nothing_changed"


def test_refused_details_show_each_problem_at_its_field(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    response = post(client, f"/workflows/{ids['Invoices']}", {"name": "", "description": "Typed",
                                                              "tags": "ok, " + "t" * 51})
    assert response.status_code == 422
    page = Page(response.text)
    assert texts(page.find("h1")) == ["Invoices"]  # the stored name
    for field, message in (("name", "Enter a name."), ("tags", "A tag can have at most 50 characters.")):
        element = page.field_named(field)
        assert element.attrs.get("aria-invalid") == "true", field
        assert message in page.described_by(element), field
    assert page.field_named("tags").attrs.get("value") == "ok, " + "t" * 51  # typed values come back
    assert "Typed" in page.field_named("description").text
    page.assert_in_page_links_land()
    assert stored_workflow(database, ids["Invoices"])[0] == "Invoices" and events_after(database, before) == []


def test_a_description_has_at_most_2000_characters(client, world):
    """The textarea says so to the browser (maxlength, which counts a line break as one character,
    as the domain does after one_line_break), and a longer one is refused at its field."""
    people, ids = world
    sign_in(client, people["mia"])
    assert page_of(client, f"/workflows/{ids['Invoices']}").field_named("description").attrs.get("maxlength") == "2000"
    response = post(client, f"/workflows/{ids['Invoices']}", {"name": "Invoices", "description": "x" * 2001,
                                                              "tags": ""})
    page = Page(response.text)
    assert response.status_code == 422
    assert "The description can have at most 2000 characters." in page.described_by(page.field_named("description"))
    fits = post(client, f"/workflows/{ids['Invoices']}", {"name": "Invoices", "description": "a\r\n" + "x" * 1998,
                                                          "tags": ""})
    assert fits.status_code == 303
    assert stored_workflow(client.app.state.database, ids["Invoices"])[2] == "a\n" + "x" * 1998


def test_too_many_tags_say_how_many_are_allowed(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    response = post(client, f"/workflows/{ids['Invoices']}", {"name": "Invoices", "description": "",
                                                              "tags": ", ".join(f"t{n}" for n in range(21))})
    page = Page(response.text)
    assert "A workflow can have at most 20 tags." in page.described_by(page.field_named("tags"))


def test_duplicating_goes_back_with_a_toast(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    response = post(client, f"/workflows/{ids['Invoices']}/duplicate", {"next": "/?sort=name"})
    assert (response.status_code, response.headers["location"]) == (303, "/?sort=name&saved=workflow_duplicated")
    events = events_after(database, before)
    assert [e[0] for e in events] == ["workflow.duplicated"]
    assert stored_workflow(database, events[0][3]) == ("Invoices (copy)", ids["finance"], "", ["money", "shared"])
    assert "Workflow duplicated." in page_of(client, response.headers["location"]).toasts()[0].text


def test_duplicating_on_the_page_of_a_workflow_opens_the_copy(client, world):
    """From the workflow's own page (no list to go back to) the answer is the copy's page, where
    one goes on working on it."""
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    page = page_of(client, f"/workflows/{ids['Invoices']}")
    form = page.find("form", action=f"/workflows/{ids['Invoices']}/duplicate")[0]
    assert not [e for e in page.find("input", name="next") if e.inside("form") is form]
    before = last_event(database)
    response = post(client, f"/workflows/{ids['Invoices']}/duplicate")
    copy_id = events_after(database, before)[0][3]
    assert (response.status_code, response.headers["location"]) == (
        303, f"/workflows/{copy_id}?saved=workflow_duplicated")
    copied = page_of(client, response.headers["location"])
    assert texts(copied.find("h1")) == ["Invoices (copy)"] and "Workflow duplicated." in copied.toasts()[0].text


def test_moving_goes_back_to_the_workflow_with_a_toast(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    response = post(client, f"/workflows/{ids['Invoices']}/move", {"project_id": str(ids["mia"])})
    assert (response.status_code, response.headers["location"]) == (303,
                                                                     f"/workflows/{ids['Invoices']}?saved=workflow_moved")
    assert stored_workflow(database, ids["Invoices"])[1] == ids["mia"]
    assert [(e[0], e[4]) for e in events_after(database, before)] == [
        ("workflow.moved", {"from": ids["finance"], "to": ids["mia"]})]
    assert "Workflow moved." in page_of(client, response.headers["location"]).toasts()[0].text


def test_moving_to_its_own_project_changes_nothing_and_says_so(client, world):
    """The dialog has the workflow's project chosen: Move without another choice records nothing,
    and the toast says that nothing changed, from the workflow's page and from a list alike."""
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    stored = stored_workflow(database, ids["Invoices"])
    response = post(client, f"/workflows/{ids['Invoices']}/move", {"project_id": str(ids["finance"])})
    assert (response.status_code, response.headers["location"]) == (
        303, f"/workflows/{ids['Invoices']}?saved=nothing_changed")
    listed = post(client, f"/workflows/{ids['Invoices']}/move", {"project_id": str(ids["finance"]), "next": "/?q=in"})
    assert listed.headers["location"] == "/?q=in&saved=nothing_changed"
    assert stored_workflow(database, ids["Invoices"]) == stored and events_after(database, before) == []
    assert "Nothing changed." in page_of(client, response.headers["location"]).toasts()[0].text


def test_moving_from_a_list_goes_back_to_the_list(client, world):
    """The dialog of a row sends the list's address (next), like Duplicate: the answer is the list
    as it was, with the toast; only a path on this site."""
    people, ids = world
    sign_in(client, people["mia"])
    response = post(client, f"/workflows/{ids['Invoices']}/move", {"project_id": str(ids["mia"]), "next": "/?tag=money"})
    assert (response.status_code, response.headers["location"]) == (303, "/?tag=money&saved=workflow_moved")
    assert stored_workflow(client.app.state.database, ids["Invoices"])[1] == ids["mia"]
    response = post(client, f"/workflows/{ids['Invoices']}/move", {"project_id": str(ids["finance"]),
                                                                  "next": "//evil.example/x"})
    assert (response.status_code, response.headers["location"]) == (303, "/?saved=workflow_moved")


def test_deleting_from_a_list_goes_back_to_the_list(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    response = post(client, f"/workflows/{ids['Notes']}/delete", {"next": "/?sort=name&q=n"})
    assert (response.status_code, response.headers["location"]) == (303, "/?sort=name&q=n&saved=workflow_deleted")
    assert stored_workflow(database, ids["Notes"]) is None
    assert [e[0] for e in events_after(database, before)] == ["workflow.trashed"]
    page = page_of(client, response.headers["location"])
    assert "Workflow moved to the trash." in page.toasts()[0].text
    response = post(client, f"/workflows/{ids['Invoices']}/delete", {"next": "https://evil.example/"})
    assert (response.status_code, response.headers["location"]) == (303, "/?saved=workflow_deleted")


def test_moving_into_a_project_one_may_not_see_is_the_404_page(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    for target in (str(ids["otto"]), "999999", "nonsense", ""):
        response = post(client, f"/workflows/{ids['Invoices']}/move", {"project_id": target})
        assert response.status_code == 404, target
    assert stored_workflow(database, ids["Invoices"])[1] == ids["finance"] and events_after(database, before) == []


def test_deleting_goes_to_the_project_with_a_toast(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    response = post(client, f"/workflows/{ids['Invoices']}/delete")
    assert (response.status_code, response.headers["location"]) == (303,
                                                                     f"/projects/{ids['finance']}?saved=workflow_deleted")
    assert stored_workflow(database, ids["Invoices"]) is None
    assert [e[0] for e in events_after(database, before)] == ["workflow.trashed"]
    page = page_of(client, response.headers["location"])
    assert "Workflow moved to the trash." in page.toasts()[0].text and row_names(page) == []


WRITES = (("/workflows/{id}", {"name": "X", "description": "", "tags": ""}), ("/workflows/{id}/duplicate", {}),
          ("/workflows/{id}/move", {"project_id": "{mia}"}), ("/workflows/{id}/delete", {}))


@pytest.mark.parametrize(("path", "data"), WRITES)
def test_a_change_of_a_workflow_one_may_not_see_is_the_404_page(client, world, path, data):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["otto"])
    before = last_event(database)
    response = post(client, path.format(id=ids["Invoices"]), {k: v.format(**ids) for k, v in data.items()})
    assert response.status_code == 404
    assert Page(response.text).find("div", cls="sidebar")
    assert stored_workflow(database, ids["Invoices"])[0] == "Invoices" and events_after(database, before) == []


@pytest.mark.parametrize(("path", "data"), [*WRITES, ("/workflows", {"name": "X", "project_id": "{finance}"})])
def test_a_change_a_viewer_may_not_make_is_the_403_page(client, world, path, data):
    """Mia sees Finance as a viewer: its workflows open, every change of one (and a new one in it)
    is the 403 page that says why (R4, R5), and nothing changes."""
    people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["mia"], "viewer")
    sign_in(client, people["mia"])
    page_of(client, f"/workflows/{ids['Invoices']}")
    before, stored = last_event(database), stored_workflow(database, ids["Invoices"])
    response = post(client, path.format(id=ids["Invoices"]), {k: v.format(**ids) for k, v in data.items()})
    assert response.status_code == 403
    page = Page(response.text)
    assert texts(page.find("p", cls="error-text")) == [
        "You don't have permission for this in the project. Ask the project's owner."]
    assert stored_workflow(database, ids["Invoices"]) == stored and events_after(database, before) == []


@pytest.mark.parametrize(("path", "data"), WRITES)
def test_a_change_of_a_deleted_workflow_is_the_404_page(client, world, path, data):
    """Review Focus 3: a form sent after the workflow was deleted (another tab, another person)."""
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    with database.session() as db:
        workflows.delete(db, people["mia"], ids["Invoices"])
    response = post(client, path.format(id=ids["Invoices"]), {k: v.format(**ids) for k, v in data.items()})
    assert response.status_code == 404
    assert texts(Page(response.text).find("h1")) == ["Page not found"]


@pytest.mark.parametrize(("path", "data", "step"), [
    ("/workflows/{id}", {"name": "Renamed", "description": "", "tags": ""}, "_name"),
    ("/workflows/{id}/move", {"project_id": "{mia}"}, "get_visible"),
])
def test_a_workflow_deleted_meanwhile_is_the_404_page(client, world, monkeypatch, path, data, step):
    """Deleted between the check and the write (projects.not_found_if_gone): 404, not 500."""
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    token = form_token(client, "/")
    module = workflows if step == "_name" else projects
    delete_meanwhile(monkeypatch, database, module, step, Workflow, ids["Invoices"])
    response = client.post(path.format(id=ids["Invoices"]),
                           data={"csrf_token": token, **{k: v.format(**ids) for k, v in data.items()}})
    assert response.status_code == 404


ALL_WRITES = ("/workflows", "/workflows/{id}", "/workflows/{id}/duplicate", "/workflows/{id}/move",
              "/workflows/{id}/delete")


@pytest.mark.parametrize("path", ALL_WRITES)
def test_a_workflow_change_without_its_csrf_token_is_refused(client, world, path):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    response = client.post(path.format(id=ids["Invoices"]), data={
        "csrf_token": "forged", "name": "Forged", "description": "", "tags": "", "project_id": str(ids["mia"]),
        "next": "/"})
    assert response.status_code == 403
    assert stored_workflow(database, ids["Invoices"]) == ("Invoices", ids["finance"], "", ["money", "shared"])
    assert events_after(database, before) == []


@pytest.mark.parametrize("path", ALL_WRITES)
def test_a_workflow_change_needs_a_signed_in_user(client, world, path):
    people, ids = world
    response = client.post(path.format(id=ids["Invoices"]), data={"name": "X", "next": "/"})
    assert (response.status_code, response.headers.get("location", "")[:6]) == (303, "/login")


# --- whether an environment is on (design of roles and workflow permissions, W5) -------------------

def _switch(client, workflow_id, *, uat=None, production=None, deploy=False) -> None:
    with client.app.state.database.session() as db:
        workflow = db.get(Workflow, workflow_id)
        if deploy:
            workflow.production_version_id = workflow.uat_version_id
        if uat is not None:
            workflow.uat_active = uat
        if production is not None:
            workflow.production_active = production


def _pills(page: Page, workflow_id: int | None = None) -> list[tuple[str, bool]]:
    found = page.find(cls="env-pill")
    if workflow_id is not None:
        row = page.find("a", href=f"/workflows/{workflow_id}", cls="workflow-name")[0].inside("li")
        found = [pill for pill in found if pill.inside("li") is row]
    return [(" ".join(pill.text.split()), "env-off" in pill.classes()) for pill in found]


def test_the_pills_say_whether_an_environment_is_on(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    assert _pills(page_of(client, "/"), ids["Invoices"]) == [("UAT v1 · off", True), ("Production: not deployed", False)]
    _switch(client, ids["Invoices"], uat=True, deploy=True)
    assert _pills(page_of(client, "/"), ids["Invoices"]) == [("UAT v1", False), ("Production v1 · off", True)]
    _switch(client, ids["Invoices"], production=True)
    page = page_of(client, f"/workflows/{ids['Invoices']}")
    assert _pills(page) == [("UAT v1", False), ("Production v1", False)]


def test_the_versions_of_the_page_say_off(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    facts = " ".join(texts(page_of(client, f"/workflows/{ids['Invoices']}").find("section", cls="card")))
    assert "Version 1, off" in facts
    _switch(client, ids["Invoices"], uat=True)
    facts = " ".join(texts(page_of(client, f"/workflows/{ids['Invoices']}").find("section", cls="card")))
    assert "Version 1, off" not in facts and "Version 1" in facts


# --- the editor's preview (design of the editor, E1) ------------------------------------------------

def test_the_editor_card_shows_the_flow_and_opens_the_editor(client, world, tmp_path, monkeypatch):
    import json as json_module

    from flowyard.web import editor as editor_page

    manifest = tmp_path / "manifest.json"
    manifest.write_text(json_module.dumps({"src/main.js": {"file": "assets/main-abc.js", "css": [], "isEntry": True}}))
    monkeypatch.setattr(editor_page, "MANIFEST", manifest)
    people, ids = world
    set_role(client.app.state.database, ids["finance"], people["mia"], "viewer")
    sign_in(client, people["mia"])
    page = page_of(client, f"/workflows/{ids['Invoices']}")
    preview = page.by_id("editor")
    assert preview.attrs["data-preview"] == "true" and preview.attrs["data-workflow"] == str(ids["Invoices"])
    assert page.find("a", href=f"/workflows/{ids['Invoices']}/editor")
    assert page.find("script", src="/static/editor/assets/main-abc.js")
    assert "The preview needs JavaScript." in " ".join(texts(page.find("noscript")))
