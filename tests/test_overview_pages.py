# SPDX-License-Identifier: AGPL-3.0-or-later
"""The overview (/), the list of all projects (/projects), a project's page (/projects/{id}) and
the projects in the side panel: who sees what (R3, R5), the filters from the address, the empty
states, the pages of a long list, the list as a fragment, the changes of team projects (CSRF,
toast, audit, problems at their fields) and no inline code in either language.

The people and workflows are those of tests/_world.py: Olivia owns the instance, Adam is an
admin, Mia and Otto are members; Finance is a team project with Mia as a member."""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

import flowyard
from flowyard import i18n, projects, roles, workflows
from flowyard.web import overview
from flowyard.models import Project, ProjectMember, User
from tests._world import build, events_after, last_event, set_role, sign_in, use_language
from tests.conftest import form_token
from tests.test_forms import Page, page_of, texts
from tests.test_no_inline_js import inline_problems
from tests.test_project_colors import smallest_distance
from tests.test_shell import sidebar

API = {"X-Flowyard": "1"}


@pytest.fixture
def world(client):
    return build(client.app.state.database)


def row_names(page: Page) -> list[str]:
    return texts(page.find("a", cls="workflow-name"))


def add_workflows(client, user, project_id: int, *names: str, tags: tuple[str, ...] = ()) -> list[int]:
    found = []
    with client.app.state.database.session() as db:
        for name in names:
            workflow = workflows.create(db, user, name=name, project_id=project_id)
            if tags:
                workflows.update(db, user, workflow.id, name=name, description="", tags=list(tags))
            found.append(workflow.id)
    return found


def select_of(page: Page, name: str, field_id: str | None = None):
    """The select `name`, or the one with the id `field_id` when more fields have that name (the
    project of "New workflow" and of the dialog Move to project)."""
    if field_id is None:
        return page.field_named(name)
    found = page.by_id(field_id)
    assert found is not None and found.attrs.get("name") == name, field_id
    return found


def selected(page: Page, name: str, field_id: str | None = None) -> str | None:
    """The value of the chosen option of the select `name` (the first one when none is marked)."""
    select_element = select_of(page, name, field_id)
    options, inside = [], False
    for element in page.elements:
        if element is select_element:
            inside = True
        elif inside and element.tag == "option":
            options.append(element)
        elif inside and element.tag in ("select", "button", "input"):
            break
    chosen = [option for option in options if "selected" in option.attrs] or options[:1]
    return chosen[0].attrs.get("value") if chosen else None


def marked(page: Page, name: str) -> list[str]:
    """The values of the options of the select `name` that carry `selected`."""
    select_element, found, inside = page.field_named(name), [], False
    for element in page.elements:
        if element is select_element:
            inside = True
        elif inside and element.tag == "option":
            if "selected" in element.attrs:
                found.append(element.attrs.get("value"))
        elif inside and element.tag in ("select", "button", "input"):
            break
    return found


def options_of(page: Page, name: str, field_id: str | None = None) -> list[tuple[str, str]]:
    """(value, text) of the options of the select `name`."""
    select_element, found, inside = select_of(page, name, field_id), [], False
    for element in page.elements:
        if element is select_element:
            inside = True
        elif inside and element.tag == "option":
            found.append((element.attrs.get("value"), " ".join(element.text.split())))
        elif inside and element.tag in ("select", "button", "input"):
            break
    return found


# --- the overview -------------------------------------------------------------------------------

def test_the_overview_is_the_start_page_of_a_signed_in_user(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    page = page_of(client, "/")
    assert texts(page.find("h1")) == ["Overview"]
    assert texts(page.find("p", cls="subtitle")) == ["Every workflow from every project you have access to."]
    assert page.find("a", cls="btn", href="#new")  # "New workflow" opens the form below
    assert "New workflow" in texts(page.find("a", href="#new"))
    assert sorted(row_names(page)) == ["Invoices", "Notes"]


def test_the_overview_sends_a_visitor_to_sign_in(client, world):
    response = client.get("/")
    assert (response.status_code, response.headers["location"]) == (303, "/login")


@pytest.mark.parametrize(("person", "names"), [("owner", ["Invoices", "Plan"]), ("admin", ["Invoices"]),
                                              ("mia", ["Invoices", "Notes"]), ("otto", ["List"])])
def test_everybody_sees_the_workflows_of_their_projects(client, world, person, names):
    """Owners and admins see their personal project and the team projects by default (R5);
    members their personal project and the teams they are in (R3)."""
    people, _ids = world
    sign_in(client, people[person])
    assert sorted(row_names(page_of(client, "/"))) == names


def test_the_project_filter_comes_from_the_address(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    page = page_of(client, f"/?project={ids['finance']}")
    assert row_names(page) == ["Invoices"]
    assert selected(page, "project") == str(ids["finance"])
    assert options_of(page, "project") == [("", "All projects"), (str(ids["mia"]), "Personal"),
                                           (str(ids["finance"]), "Finance")]


def test_the_tag_filter_comes_from_the_address(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    page = page_of(client, "/?tag=SHARED")
    assert sorted(row_names(page)) == ["Invoices", "Notes"]
    assert [value for value, _text in options_of(page, "tag")] == ["", "mia-only", "money", "shared"]
    assert row_names(page_of(client, "/?tag=money")) == ["Invoices"]


def test_the_tag_select_chooses_the_tag_the_address_folds_to(client, world):
    """The list filters by the folded tag (?tag=uctenky lists the workflow with the tag spelled
    with its capital and accents), and so does the select: it marks that tag, so the filter it
    shows is the list's, and a redraw in place keeps it."""
    people, ids = world
    add_workflows(client, people["mia"], ids["mia"], "Bills", tags=("Účtenky",))
    sign_in(client, people["mia"])
    for path in ("/?tag=uctenky", "/?tag=%C3%9A%C4%8CTENKY", f"/projects/{ids['mia']}?tag=uctenky"):
        page = page_of(client, path)
        assert row_names(page) == ["Bills"], path
        assert marked(page, "tag") == ["Účtenky"], path
        assert [value for value, _text in options_of(page, "tag")].count("Účtenky") == 1, path
        assert "uctenky" not in [value for value, _text in options_of(page, "tag")], path


def tag_options(response) -> list[tuple[str, bool]]:
    """(value, chosen) of the options the list brings for the tag select (<template data-tag-options>)."""
    found = re.findall(r"<template data-tag-options>(.*?)</template>", response.text, re.DOTALL)
    assert len(found) == 1
    return [(unescape(value), " selected" in rest)
            for value, rest in re.findall(r'<option value="([^"]*)"([^>]*)>', found[0])]


def test_the_list_brings_the_tags_of_its_projects_for_the_select(client, world):
    """A change of the project in place changes the tags one can choose: the fragment brings them
    (the page has them too), the chosen one marked."""
    people, ids = world
    sign_in(client, people["mia"])
    response = client.get(f"/?fragment=list&project={ids['finance']}&tag=SHARED")
    assert tag_options(response) == [("", False), ("money", False), ("shared", True)]
    assert tag_options(client.get(f"/?fragment=list&project={ids['mia']}")) == [
        ("", True), ("mia-only", False), ("shared", False)]
    assert tag_options(client.get("/")) == [("", True), ("mia-only", False), ("money", False), ("shared", False)]
    assert tag_options(client.get(f"/projects/{ids['finance']}?fragment=list")) == [
        ("", True), ("money", False), ("shared", False)]


def test_after_a_change_of_the_project_a_tag_it_does_not_have_is_dropped(client, world):
    """overview.js says when the project changed (changed=project): a tag the new project offers
    stays, one it does not is dropped from the list, its address and the select. Otherwise (a
    link, the page) a tag nobody has any more stays in the select, so it shows the filter."""
    people, ids = world
    sign_in(client, people["mia"])
    kept = client.get(f"/?fragment=list&project={ids['finance']}&tag=shared&changed=project")
    assert row_names(Page(kept.text)) == ["Invoices"]
    assert Page(kept.text).find(id="workflow-list")[0].attrs.get("data-here") == \
        f"/?project={ids['finance']}&tag=shared"
    assert ("shared", True) in tag_options(kept)
    dropped = client.get(f"/?fragment=list&project={ids['finance']}&tag=mia-only&changed=project")
    assert row_names(Page(dropped.text)) == ["Invoices"]
    assert Page(dropped.text).find(id="workflow-list")[0].attrs.get("data-here") == f"/?project={ids['finance']}"
    assert tag_options(dropped) == [("", True), ("money", False), ("shared", False)]
    stays = client.get(f"/?fragment=list&project={ids['finance']}&tag=mia-only")
    assert row_names(Page(stays.text)) == []
    assert tag_options(stays) == [("", False), ("mia-only", True), ("money", False), ("shared", False)]
    page = page_of(client, f"/?project={ids['finance']}&tag=mia-only")
    assert marked(page, "tag") == ["mia-only"] and row_names(page) == []


def test_the_search_ignores_case_and_diacritics(client, world):
    people, ids = world
    add_workflows(client, people["owner"], ids["owner"], "Účtenky", "Úterní report", "Zálohy")
    add_workflows(client, people["owner"], ids["owner"], "Bills", tags=("Faktury",))
    sign_in(client, people["owner"])
    assert row_names(page_of(client, "/?q=uctenky")) == ["Účtenky"]
    assert row_names(page_of(client, "/?q=%C3%9A%C4%8CTENKY")) == ["Účtenky"]  # the capitals, with their marks
    assert row_names(page_of(client, "/?q=+REPORT+")) == ["Úterní report"]
    assert row_names(page_of(client, "/?q=faktury")) == ["Bills"]  # a tag matches too
    page = page_of(client, "/?q=uctenky")
    assert page.field_named("q").attrs.get("value") == "uctenky"


@pytest.mark.parametrize("query", ["q=%00", "q=a%00b", "q=in%01", "q=in%1F", "q=%7F", "tag=%00", "tag=money%00",
                                   "tag=%1F", "q=in&tag=money%0A"])
@pytest.mark.parametrize("path", ["/?{query}", "/?fragment=list&{query}", "/projects/{finance}?{query}",
                                  "/projects/{finance}?fragment=list&{query}"])
def test_a_control_character_in_the_search_or_the_tag_matches_nothing(client, world, path, query):
    """No name or tag holds a control character (they are refused there), and PostgreSQL refuses
    a NUL even as a parameter of a query: a search or a tag with one finds nothing, on both
    databases, instead of an error."""
    people, ids = world
    sign_in(client, people["mia"])
    page = page_of(client, path.format(query=query, **ids))
    assert row_names(page) == [] and texts(page.find(cls="list-count")) == ["0 workflows"]


def test_the_order_comes_from_the_address(client, world):
    people, ids = world
    add_workflows(client, people["owner"], ids["owner"], "žádosti", "Účtenky", "abc", "Zálohy")
    sign_in(client, people["owner"])
    page = page_of(client, "/?sort=name")
    assert row_names(page) == ["abc", "Invoices", "Plan", "Účtenky", "žádosti", "Zálohy"]
    assert selected(page, "sort") == "name"
    assert row_names(page_of(client, "/?sort=created"))[:2] == ["Zálohy", "abc"]  # the newest first
    assert row_names(page_of(client, "/"))[0] == "Zálohy"  # the last changed first


def test_an_unknown_order_and_a_wrong_page_fall_back(client, world, monkeypatch):
    """The page is lenient where the API refuses (422): an unknown order is the default one, a
    page past the end shows the last one, a page that is no number the first one."""
    people, ids = world
    monkeypatch.setattr(overview, "DEFAULT_LIST_SIZE", 1)
    sign_in(client, people["mia"])
    page = page_of(client, "/?sort=nonsense")
    assert marked(page, "sort") == ["updated"] and len(row_names(page)) == 1
    assert "nonsense" not in page.find("a", rel="next")[0].attrs["href"]  # the pages do not carry it on
    last = page_of(client, "/?page=99")
    assert texts(last.find(cls="pager-status")) == ["Page 2 of 2"]
    # Only digits 0-9 are a number: "-3", a superscript two and an Arabic-Indic two are none.
    # Nor are thousands of digits, more than Python turns into a number.
    for page_value in ("abc", "-3", "%C2%B2", "%D9%A2", "9" * 5000):
        assert texts(page_of(client, f"/?page={page_value}").find(cls="pager-status")) == ["Page 1 of 2"], page_value
    for project_value in (f"x{ids['finance']}", f"-{ids['finance']}", "9" * 5000):  # no number: no filter
        assert len(row_names(page_of(client, f"/?project={project_value}"))) == 1, project_value
        assert texts(page_of(client, f"/?project={project_value}").find(cls="list-count")) == ["2 workflows"]


def test_the_pages_of_a_long_list_link_to_each_other(client, world, monkeypatch):
    people, ids = world
    add_workflows(client, people["owner"], ids["owner"], "Q1", "Q2", "Q3")
    monkeypatch.setattr(overview, "DEFAULT_LIST_SIZE", 2)
    sign_in(client, people["owner"])
    first = page_of(client, "/?sort=name&q=q")
    assert row_names(first) == ["Q1", "Q2"]
    pager = first.find("nav", cls="pager")
    assert len(pager) == 1 and pager[0].attrs.get("aria-label") == "Pages"
    assert texts(first.find(cls="pager-status")) == ["Page 1 of 2"]
    following = first.find("a", rel="next")
    assert len(following) == 1 and not first.find("a", rel="prev")
    target = urlsplit(following[0].attrs["href"])
    assert target.path == "/" and parse_qs(target.query) == {"q": ["q"], "sort": ["name"], "page": ["2"]}
    second = page_of(client, following[0].attrs["href"])
    assert row_names(second) == ["Q3"]
    assert second.find("a", rel="prev") and not second.find("a", rel="next")
    assert not page_of(client, "/?q=plan").find("nav", cls="pager")  # one page: no pager


def test_the_filter_bar_works_without_javascript(client, world):
    """A GET form to the same page with the search, the project, the tag, the order and the
    button "Filter"; the count of what it found next to it."""
    people, ids = world
    sign_in(client, people["mia"])
    page = page_of(client, "/?q=in&sort=name")
    forms = page.find("form", cls="filters")
    assert len(forms) == 1 and forms[0].attrs.get("method") == "get" and forms[0].attrs.get("action") == "/"
    assert forms[0].attrs.get("role") == "search"
    for name in ("q", "project", "tag", "sort"):
        field = page.field_named(name)
        label = page.find("label", **{"for": field.attrs["id"]})
        assert len(label) == 1 and texts(label)[0], name  # every control has its label
    assert texts(page.find("button", cls="filter-button")) == ["Filter"]
    assert options_of(page, "sort") == [("updated", "Last updated"), ("name", "By name"), ("created", "Newest")]
    assert texts(page.find(cls="list-count")) == ["1 workflow"]
    assert texts(page_of(client, "/").find(cls="list-count")) == ["2 workflows"]


def test_the_list_alone_comes_as_a_fragment(client, world):
    """Task 5 fetches the list with fetch(): ?fragment=list answers only _workflow_list.html."""
    people, ids = world
    sign_in(client, people["mia"])
    response = client.get("/?fragment=list&tag=money")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/html")
    assert "<html" not in response.text and 'class="sidebar"' not in response.text and "<h1" not in response.text
    page = Page(response.text)
    assert row_names(page) == ["Invoices"]
    root = page.find(id="workflow-list")
    assert len(root) == 1 and "data-list" in root[0].attrs and root[0].attrs.get("data-here") == "/?tag=money"
    assert texts(page.find(cls="list-count")) == ["1 workflow"] and "data-list-count" in page.find(cls="list-count")[0].attrs
    assert inline_problems(response.text) == []
    assert not page.find("dialog") and not page.find("form", cls="filters")
    project = Page(client.get(f"/projects/{ids['finance']}?fragment=list").text)
    assert row_names(project) == ["Invoices"] and not project.find(cls="project-chip")
    assert project.find(id="workflow-list")[0].attrs.get("data-here") == f"/projects/{ids['finance']}"


def test_the_fragment_shows_what_the_page_shows_with_the_same_filters(client, world):
    """The list the script puts in place is the page's own list for that address: the same rows,
    the same count, the same pages, the address it stands for (data-here) without the defaults."""
    people, ids = world
    add_workflows(client, people["mia"], ids["mia"], "Účtenky", "Úterní report")
    sign_in(client, people["mia"])
    for query in ("q=uctenky", "q=in&sort=name", f"project={ids['finance']}", "tag=shared&sort=created", "sort=updated",
                  "sort=nonsense&page=7"):
        whole, alone = page_of(client, f"/?{query}"), page_of(client, f"/?{query}&fragment=list")
        assert row_names(alone) == row_names(whole), query
        assert texts(alone.find(cls="list-count")) == texts(whole.find(cls="list-count")), query
        assert alone.find(id="workflow-list")[0].attrs == whole.find(id="workflow-list")[0].attrs, query
    here = page_of(client, "/?sort=updated&q=&tag=&project=&fragment=list").find(id="workflow-list")[0]
    assert here.attrs.get("data-here") == "/"


@pytest.mark.parametrize(("person", "path", "names"), [
    ("otto", "/?fragment=list", ["List"]),
    ("otto", "/?fragment=list&tag=shared", []),
    ("otto", "/?fragment=list&q=notes", []),
    ("admin", "/?fragment=list", ["Invoices"]),
    ("mia", "/?fragment=list&tag=otto-only", []),
])
def test_the_fragment_shows_nothing_of_others(client, world, person, path, names):
    people, ids = world
    sign_in(client, people[person])
    response = client.get(path)
    assert response.status_code == 200
    assert sorted(row_names(Page(response.text))) == names
    for name in {"Invoices", "Notes", "Plan", "List"} - set(names):
        assert f">{name}<" not in response.text, name


@pytest.mark.parametrize("path", ["/?fragment=list&project={finance}", "/?fragment=list&project={mia}",
                                  "/projects/{finance}?fragment=list", "/projects/{mia}?fragment=list",
                                  "/projects/999999?fragment=list"])
def test_the_fragment_of_a_project_one_may_not_see_is_404(client, world, path):
    people, ids = world
    sign_in(client, people["otto"])
    response = client.get(path.format(**ids))
    assert response.status_code == 404
    assert "Invoices" not in response.text and "Notes" not in response.text


def test_the_fragment_needs_a_signed_in_user(client, world):
    response = client.get("/?fragment=list")
    assert response.status_code == 303 and "workflow-row" not in response.text


def test_a_list_page_redraws_its_list_in_place_with_javascript(client, world):
    """overview.js (only on the pages with a list) fetches ?…&fragment=list when a filter changes
    and puts it into [data-list]; a live region next to the list says how many it found; a network
    error shows the toast kept in <template id="list-error">. The filter form is marked for it."""
    people, ids = world
    sign_in(client, people["mia"])
    for path in ("/", f"/projects/{ids['finance']}"):
        response = client.get(path)
        page = Page(response.text)
        assert [(re.sub(r"\?v=[0-9a-f]{12}$", "", s.attrs.get("src") or ""), "defer" in s.attrs)
                for s in page.find("script")] == \
            [("/static/js/app.js", True), ("/static/js/overview.js", True)], path
        assert "data-filters" in page.find("form", cls="filters")[0].attrs, path
        status = [e for e in page.elements if "data-list-status" in e.attrs]
        assert len(status) == 1 and status[0].attrs.get("role") == "status" and status[0].text == "", path
        assert "sr-only" in status[0].classes() and status[0].inside(id="workflow-list") is None, path
        template = re.search(r'<template id="list-error">(.*?)</template>', response.text, re.DOTALL)
        assert template, path
        toast = Page(template.group(1))
        assert toast.find(cls="toast-error") and toast.find(role="alert"), path
        assert texts(toast.find("p", cls="toast-text")) == [
            "The list could not be loaded. Check the connection and try again."], path
    for path in ("/account", "/projects"):
        assert [re.sub(r"\?v=[0-9a-f]{12}$", "", s.attrs.get("src") or "")
                for s in page_of(client, path).find("script")] == ["/static/js/app.js"], path
    # A workflow's page has no script of its runs any more: Runs opens the editor (plan 17, Task 4). Its Details show the
    # hours of its files only for the choice that takes them (plan 90)
    assert [re.sub(r"\?v=[0-9a-f]{12}$", "", s.attrs.get("src") or "")
            for s in page_of(client, f"/workflows/{ids['Invoices']}").find("script")] == \
        ["/static/js/app.js", "/static/js/fields-by-choice.js"]


def test_the_project_filter_of_somebody_elses_project_is_the_404_page(client, world):
    people, ids = world
    sign_in(client, people["otto"])
    page = page_of(client, f"/?project={ids['finance']}", 404)
    assert page.find("div", cls="sidebar") and texts(page.find("h1")) == ["Page not found"]


def test_a_row_shows_the_project_tags_who_changed_it_and_the_versions(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    page = page_of(client, "/?tag=money")
    rows = page.find("li", cls="workflow-row")
    assert len(rows) == 1
    row = " ".join(rows[0].text.split())
    assert page.find("a", cls="workflow-name", href=f"/workflows/{ids['Invoices']}")
    assert [e.classes() for e in page.find(cls="tile") if rows[0] in e.parents] == [["tile", "pc-7db2ff"]]
    chip = page.find("a", cls="project-chip", href=f"/projects/{ids['finance']}")
    assert texts(chip) == ["Finance"]  # with a square of Finance's colour
    assert [e.classes() for e in page.find(cls="swatch") if chip[0] in e.parents] == [["swatch", "pc-7db2ff"]]
    assert texts(page.find(cls="tag")) == ["money", "shared"]
    assert "Updated just now, Mia" in row
    assert texts(page.find(cls="env-pill")) == ["UAT v1 · off", "Production: not deployed"]  # nothing runs yet (W5)


def test_the_menu_of_a_row_is_a_button_with_a_menu(client, world):
    """⋯ is a button that opens a small menu (role menu, arrow keys in overview.js): Open, Duplicate
    (a POST form of its own, outside the menu), Move to project… and Delete…, which open the list's
    dialogs with the row's workflow. Without JavaScript the row has a link to the workflow's page
    instead, where its actions are."""
    people, ids = world
    sign_in(client, people["mia"])
    page = page_of(client, "/?tag=money")
    workflow = ids["Invoices"]
    buttons = page.find("button", cls="more-button")
    assert len(buttons) == 1 and not page.find("details") and not page.find("summary")
    button = buttons[0]
    assert button.attrs.get("type") == "button" and "data-menu-button" in button.attrs
    assert (button.attrs.get("aria-haspopup"), button.attrs.get("aria-expanded")) == ("menu", "false")
    assert button.attrs.get("aria-label") == "Actions for Invoices" and texts([button]) == [""]
    menu = page.by_id(button.attrs.get("aria-controls") or "")
    assert menu is not None and menu.attrs.get("role") == "menu" and "hidden" in menu.attrs
    assert menu.attrs.get("aria-label") == "Actions for Invoices"
    items = [e for e in page.elements if e.attrs.get("role") == "menuitem" and menu in e.parents]
    assert texts(items) == ["Open", "Duplicate", "Move to project…", "Delete…"]
    assert all(item.attrs.get("tabindex") == "-1" for item in items)  # the arrow keys move between them
    assert (items[0].tag, items[0].attrs.get("href")) == ("a", f"/workflows/{workflow}")
    duplicate = page.by_id(items[1].attrs.get("form") or "")
    assert items[1].tag == "button" and items[1].attrs.get("type") == "submit" and duplicate is not None
    assert (duplicate.tag, duplicate.attrs.get("method"), duplicate.attrs.get("action")) == \
        ("form", "post", f"/workflows/{workflow}/duplicate")
    assert menu not in duplicate.parents  # a form is no item of a menu
    move, delete = items[2], items[3]
    assert (move.attrs.get("data-dialog"), move.attrs.get("data-dialog-action"), move.attrs.get("data-dialog-value")) == \
        ("move-workflow", f"/workflows/{workflow}/move", str(ids["finance"]))
    assert (move.attrs.get("data-dialog-name"), delete.attrs.get("data-dialog-name")) == ("Invoices", "Invoices")
    assert (delete.attrs.get("data-dialog"), delete.attrs.get("data-dialog-action")) == \
        ("delete-workflow", f"/workflows/{workflow}/delete")
    assert "menu-danger" in delete.classes() and "danger" not in delete.classes()
    assert [e.attrs.get("role") for e in page.elements if menu in e.parents and e.tag == "div"] == ["separator"]
    fallback = [link for link in page.find("a", href=f"/workflows/{workflow}") if link.inside("noscript")]
    assert len(fallback) == 1 and fallback[0].attrs.get("aria-label") == "Actions for Invoices"
    assert not page.find("a", href=f"/workflows/{workflow}#move")


def test_the_dialogs_of_the_rows_offer_only_the_projects_one_sees(client, world):
    """Move to project lists the viewer's projects (Review Focus 1: never another's personal one);
    both dialogs go back to the list as it is shown (next), with the CSRF token."""
    people, ids = world
    sign_in(client, people["otto"])
    page = page_of(client, "/")
    assert options_of(page, "project_id", field_id="field-move-project") == [(str(ids["otto"]), "Personal")]
    # An owner's list holds their personal project and the teams, not the personal ones of others
    # (R5), unless the list is filtered by one of those: then its rows can stay where they are.
    sign_in(client, people["owner"])
    assert options_of(page_of(client, "/"), "project_id", field_id="field-move-project") == \
        [(str(ids["owner"]), "Personal"), (str(ids["finance"]), "Finance")]
    assert options_of(page_of(client, f"/?project={ids['mia']}"), "project_id", field_id="field-move-project") == \
        [(str(ids["owner"]), "Personal"), (str(ids["finance"]), "Finance"), (str(ids["mia"]), "Personal: Mia")]
    sign_in(client, people["mia"])
    page = page_of(client, "/?q=in&sort=name")
    assert options_of(page, "project_id", field_id="field-move-project") == [(str(ids["mia"]), "Personal"),
                                                                            (str(ids["finance"]), "Finance")]
    for key in ("move-workflow", "delete-workflow"):
        dialog = page.by_id(key)
        inputs = {e.attrs.get("name"): e for e in page.find("input", type="hidden") if e.inside("dialog") is dialog}
        assert inputs["next"].attrs.get("value") == "/?q=in&sort=name" and "data-list-next" in inputs["next"].attrs
        assert inputs["csrf_token"].attrs.get("value")
    delete = page.by_id("delete-workflow")
    assert texts([page.by_id("delete-workflow-title")]) == ["Delete the workflow “”?"]
    assert "It goes to the trash, switched off. An admin of the instance can restore it from there for a while." in texts([delete])[0]
    assert [texts([b])[0] for b in page.find("button", cls="danger")] == ["Delete workflow"]
    project = page_of(client, f"/projects/{ids['finance']}")
    assert options_of(project, "project_id", field_id="field-move-project") == [(str(ids["mia"]), "Personal"),
                                                                               (str(ids["finance"]), "Finance")]


def test_a_row_names_the_project_as_its_reader_calls_it(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    assert texts(page_of(client, "/?tag=mia-only").find("a", cls="project-chip")) == ["Personal"]
    sign_in(client, people["owner"])
    assert texts(page_of(client, f"/?project={ids['mia']}").find("a", cls="project-chip")) == ["Personal: Mia"]


def test_a_row_names_the_production_version_once_it_is_deployed(client, world):
    people, ids = world
    from flowyard.models import Workflow

    with client.app.state.database.session() as db:
        workflow = db.get(Workflow, ids["Invoices"])
        workflow.production_version_id = workflow.uat_version_id
    sign_in(client, people["mia"])
    assert texts(page_of(client, "/?tag=money").find(cls="env-pill")) == ["UAT v1 · off", "Production v1 · off"]


@pytest.mark.parametrize("language", ["en", "cs"])
def test_a_new_user_gets_an_empty_overview_with_a_new_workflow(client, world, language):
    people, _ids = world
    with client.app.state.database.session() as db:
        from tests._world import add_user

        newcomer = add_user(db, "Nina", "member")
    sign_in(client, newcomer)
    use_language(client, language)
    page = page_of(client, "/")
    empty = page.find(cls="empty-state")
    assert len(empty) == 1
    assert i18n.translate("There is no workflow yet.", language) in texts(empty)[0]
    assert texts(empty[0:1]) and page.find("a", cls="btn", href="#new")
    action = [e for e in page.find("a", href="#new") if "empty-action" in e.classes()]
    assert texts(action) == [i18n.translate("New workflow", language)]
    button = [e for e in page.find("button", data_dialog="new") if "empty-action" in e.classes()]
    assert texts(button) == [i18n.translate("New workflow", language)]
    assert not page.find("li", cls="workflow-row")
    assert i18n.translate("There is no workflow yet.", "cs") != "There is no workflow yet."


def test_nothing_matching_the_filter_offers_to_clear_it(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    page = page_of(client, "/?q=nothing-like-this&sort=name")
    empty = texts(page.find(cls="empty-state"))
    assert len(empty) == 1 and "Nothing matches the filter." in empty[0]
    clear = [e for e in page.find("a") if "empty-action" in e.classes()]
    assert texts(clear) == ["Clear filter"] and clear[0].attrs["href"] == "/?sort=name"
    project_page = page_of(client, f"/projects/{ids['finance']}?tag=nothing")
    clear = [e for e in project_page.find("a") if "empty-action" in e.classes()]
    assert texts(clear) == ["Clear filter"] and clear[0].attrs["href"] == f"/projects/{ids['finance']}"


def test_the_new_workflow_form_preselects_the_personal_project_or_the_projects_own(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    for path, chosen in (("/", ids["mia"]), (f"/projects/{ids['finance']}", ids["finance"])):
        page = page_of(client, path)
        section = page.by_id("new")
        assert section is not None and "reveal" in section.classes(), path
        form = page.find("form", action="/workflows")
        assert len(form) == 1 and form[0].attrs.get("method") == "post", path
        assert page.by_id("field-name").attrs.get("maxlength") == "200"
        assert selected(page, "project_id", "field-project_id") == str(chosen), path
        assert [value for value, _ in options_of(page, "project_id", "field-project_id")] == \
            [str(ids["mia"]), str(ids["finance"])]
        hidden = page.find("input", type="hidden", name="next")
        assert path in [e.attrs.get("value") for e in hidden], path


# --- the project pages --------------------------------------------------------------------------

def test_a_team_project_page_lists_its_workflows(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    page = page_of(client, f"/projects/{ids['finance']}")
    assert texts(page.find("h1")) == ["Finance"]
    assert texts(page.find("p", cls="subtitle"))[0].startswith("Money · 2 members")
    assert page.find(cls="tile-large")[0].classes() == ["tile", "tile-large", "pc-7db2ff"]
    assert row_names(page) == ["Invoices"]
    assert not page.find(cls="project-chip")  # the project of every row is this one
    forms = page.find("form", cls="filters")
    assert forms[0].attrs.get("action") == f"/projects/{ids['finance']}"
    assert not [e for e in page.elements if e.tag == "select" and e.attrs.get("name") == "project"]
    assert [value for value, _ in options_of(page, "tag")] == ["", "money", "shared"]
    # Mia is an owner of Finance (no admin): she changes and deletes it (R4).
    assert page.by_id("edit") and page.find("a", href="#edit") and page.find("a", href="#delete")


# Mia's role in Finance -> (New workflow, Edit and Delete project, the menu of a row) on its page.
PROJECT_BUTTONS = {
    "viewer": (False, False, ["Open"]),
    "runner": (False, False, ["Open"]),
    "editor": (True, False, ["Open", "Duplicate"]),  # moving and deleting are an owner's (W2)
    "owner": (True, True, ["Open", "Duplicate", "Move to project…", "Delete…"]),
}


def menu_items(page: Page, workflow_id: int) -> list[str]:
    menu = page.by_id(f"menu-{workflow_id}")
    return texts([e for e in page.elements if e.attrs.get("role") == "menuitem" and menu in e.parents])


@pytest.mark.parametrize("role", list(PROJECT_BUTTONS))
def test_the_buttons_of_a_project_follow_the_role_in_it(client, world, role):
    """R4, R5, W2: a viewer and a runner see the workflows only; an editor also gets New workflow
    and Duplicate; an owner also Move and Delete of the rows, Edit project and Delete project. What the role does not
    allow is not on the page at all, not even as a dialog or a form."""
    people, ids = world
    set_role(client.app.state.database, ids["finance"], people["mia"], role)
    sign_in(client, people["mia"])
    may_create, may_change, items = PROJECT_BUTTONS[role]
    for path in (f"/projects/{ids['finance']}", f"/projects/{ids['finance']}?q=nothing-like-this"):
        page = page_of(client, path)
        assert bool(page.find("button", data_dialog="new")) is may_create, path
        assert (page.by_id("new") is not None) is may_create, path
        assert bool(page.find("a", href="#new")) is may_create, path
        assert (page.by_id("move-workflow") is not None) is may_change, path
        assert (page.by_id("delete-workflow") is not None) is may_change, path
        assert (page.by_id("edit") is not None) is may_change and (page.by_id("delete") is not None) is may_change
    page = page_of(client, f"/projects/{ids['finance']}")
    assert menu_items(page, ids["Invoices"]) == items
    assert bool(page.find("form", action=f"/workflows/{ids['Invoices']}/duplicate")) is may_create
    empty = page_of(client, f"/projects/{ids['finance']}?q=nothing-like-this")
    assert "Nothing matches the filter." in texts(empty.find(cls="empty-state"))[0]


def test_an_empty_project_offers_a_new_workflow_only_to_an_editor(client, world):
    people, ids = world
    database = client.app.state.database
    with database.session() as db:
        empty = projects.create_team(db, people["owner"], name="Empty", color="#a39fad", description="").id
    set_role(database, empty, people["mia"], "viewer")
    sign_in(client, people["mia"])
    page = page_of(client, f"/projects/{empty}")
    assert "There is no workflow in this project yet." in texts(page.find(cls="empty-state"))[0]
    assert not page.find(data_dialog="new") and not page.find("a", href="#new")
    set_role(database, empty, people["mia"], "editor")
    page = page_of(client, f"/projects/{empty}")
    assert [e for e in page.find("button", data_dialog="new") if "empty-action" in e.classes()]


def test_the_overview_offers_only_what_the_role_allows(client, world):
    """Mia sees Finance as a viewer: its rows only open; "New workflow" and "Move to project"
    offer only the projects where she is at least an editor, while the filter still offers all she
    sees. The list redrawn in place (the fragment) follows the same rule."""
    people, ids = world
    set_role(client.app.state.database, ids["finance"], people["mia"], "viewer")
    sign_in(client, people["mia"])
    for path in ("/", "/?fragment=list"):
        page = page_of(client, path)
        assert menu_items(page, ids["Invoices"]) == ["Open"], path
        assert menu_items(page, ids["Notes"]) == ["Open", "Duplicate", "Move to project…", "Delete…"], path
        assert not page.find("form", action=f"/workflows/{ids['Invoices']}/duplicate"), path
        assert page.find("form", action=f"/workflows/{ids['Notes']}/duplicate"), path
    page = page_of(client, "/")
    assert options_of(page, "project_id", "field-project_id") == [(str(ids["mia"]), "Personal")]
    assert options_of(page, "project_id", "field-move-project") == [(str(ids["mia"]), "Personal")]
    assert options_of(page, "project") == [("", "All projects"), (str(ids["mia"]), "Personal"),
                                           (str(ids["finance"]), "Finance")]
    set_role(client.app.state.database, ids["finance"], people["mia"], "editor")
    page = page_of(client, "/")
    assert options_of(page, "project_id", "field-project_id") == [(str(ids["mia"]), "Personal"),
                                                                  (str(ids["finance"]), "Finance")]
    assert menu_items(page, ids["Invoices"]) == ["Open", "Duplicate"]  # moving and deleting: an owner's (W2)


def test_a_personal_project_says_who_sees_it(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    page = page_of(client, f"/projects/{ids['mia']}")
    assert texts(page.find("h1")) == ["Personal"]
    assert texts(page.find("p", cls="subtitle"))[0].startswith("Your workflows; only you and the admins see them.")
    assert row_names(page) == ["Notes"]
    use_language(client, "cs")
    page = page_of(client, f"/projects/{ids['mia']}")
    assert texts(page.find("h1")) == ["Osobní"]
    assert texts(page.find("p", cls="subtitle"))[0].startswith("Tvoje workflow, vidíš je jen ty a správci.")


def test_an_admin_opens_another_persons_personal_project_by_its_address(client, world):
    people, ids = world
    sign_in(client, people["owner"])
    page = page_of(client, f"/projects/{ids['mia']}")
    assert texts(page.find("h1")) == ["Personal: Mia"]
    assert row_names(page) == ["Notes"]
    assert [value for value, _ in options_of(page, "tag")] == ["", "mia-only", "shared"]
    assert row_names(page_of(client, f"/?project={ids['mia']}")) == ["Notes"]


@pytest.mark.parametrize("path", ["/projects/{finance}", "/projects/{owner}", "/projects/999999",
                                  "/projects/99999999999", "/projects/0"])
def test_a_project_one_may_not_see_is_the_404_page(client, world, path):
    people, ids = world
    sign_in(client, people["otto"])
    page = page_of(client, path.format(**ids), 404)
    assert page.find("div", cls="sidebar") and texts(page.find("h1")) == ["Page not found"]


def test_an_empty_project_says_so_and_offers_a_new_workflow(client, world):
    people, ids = world
    sign_in(client, people["admin"])
    page = page_of(client, f"/projects/{ids['admin']}")
    empty = texts(page.find(cls="empty-state"))
    assert len(empty) == 1 and "There is no workflow in this project yet." in empty[0]
    action = [e for e in page.find("a", href="#new") if "empty-action" in e.classes()]
    assert texts(action) == ["New workflow"]


def calls_of(monkeypatch, module, name: str) -> list[int]:
    """A list that gets one entry per call of module.name from now on."""
    calls, original = [], getattr(module, name)

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, counted)
    return calls


def test_a_page_reads_its_projects_once(client, world, monkeypatch):
    """The side panel reads the projects and their counts once per page; the overview reads them
    once more for its forms and filters (not once for each), a project's page and the API count
    the workflows of their one project only."""
    people, ids = world
    sign_in(client, people["owner"])
    listed, counted = calls_of(monkeypatch, projects, "visible_projects"), calls_of(monkeypatch, projects, "counts")
    page_of(client, f"/?project={ids['mia']}")
    assert (len(listed), len(counted)) == (2, 1)  # the panel, the page; the panel
    del listed[:], counted[:]
    page_of(client, f"/projects/{ids['finance']}")
    assert len(counted) == 1  # the panel
    del counted[:]
    assert client.get(f"/api/v1/projects/{ids['finance']}").json()["workflow_count"] == 1
    assert counted == []


def test_the_list_of_all_projects(client, world):
    """Everybody sees the projects of their lists with the counts; an owner or admin also the
    personal projects of the others, in a section of their own (R5)."""
    people, ids = world
    sign_in(client, people["mia"])
    page = page_of(client, "/projects")
    assert texts(page.find("h1")) == ["Projects"]
    assert texts(page.find("a", cls="project-name")) == ["Personal", "Finance"]
    assert texts(page.find(cls="project-count")) == ["1 workflow", "1 workflow"]
    assert not page.find("h2", id="others-personal")
    assert page.find("a", href="#new")  # a member makes team projects too (the owner, 3. 12.)
    sign_in(client, people["owner"])
    page = page_of(client, "/projects")
    assert texts(page.find("a", cls="project-name")) == ["Personal", "Finance", "Personal: Adam", "Personal: Mia",
                                                         "Personal: Otto"]
    assert texts(page.find("h2", id="others-personal")) == ["Personal projects of others"]
    assert page.find("a", cls="project-name", href=f"/projects/{ids['otto']}")
    assert texts(page.find("a", cls="btn", href="#new")) == ["New project"]


def test_all_projects_are_searched_and_filtered_by_kind(client, world):
    """The owner, 3. 12. (TODO): search and filters on All projects: text in the name or description (any case and
    accents), and the kind (team or personal); without JavaScript, a form of the page."""
    people, ids = world
    sign_in(client, people["owner"])
    names = lambda address: texts(page_of(client, address).find("a", cls="project-name"))  # noqa: E731
    assert names("/projects?q=FIN") == ["Finance"]
    assert names("/projects?q=mia") == ["Personal: Mia"]
    assert names("/projects?kind=team") == ["Finance"]
    assert names("/projects?kind=personal") == ["Personal", "Personal: Adam", "Personal: Mia", "Personal: Otto"]
    assert names("/projects?kind=nothing") == names("/projects")  # an odd kind is no filter
    empty = page_of(client, "/projects?q=nothing-like-this")
    assert texts(empty.find(cls="projects-none")) == ["No project matches."]
    typed = page_of(client, "/projects?q=fin&kind=team")
    assert typed.find("form", cls="projects-filters") and typed.find("input", name="q")[0].attrs["value"] == "fin"
    assert "selected" in typed.find("option", value="team")[0].attrs


# --- the side panel -----------------------------------------------------------------------------

PROJECT_LINK = re.compile(r'<a class="side-link project-link" href="([^"]+)"[^>]*>.*?'
                          r'<span class="side-text">([^<]*)</span>.*?<span class="side-count"[^>]*>([^<]*)</span>',
                          re.DOTALL)


def panel_projects(html: str) -> list[tuple[str, str, str]]:
    """(href, name, count) of the project links in the side panel."""
    return [tuple(unescape(part) for part in found) for found in PROJECT_LINK.findall(sidebar(html))]


def test_the_panel_shows_the_projects_one_sees_with_their_counts(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    html = client.get("/").text
    assert panel_projects(html) == [(f"/projects/{ids['mia']}", "Personal", "1"),
                                    (f"/projects/{ids['finance']}", "Finance", "1")]
    panel = Page(sidebar(html))
    assert texts(panel.find(cls="menu-heading")) == ["Projects"]
    assert panel.find("a", href="/projects") and panel.find("a", href="/projects#new")  # every member (3. 12.)
    sr = [t for t in texts(panel.find(cls="sr-only")) if "workflow" in t]
    assert sr == [", 1 workflow", ", 1 workflow"]
    sign_in(client, people["owner"])
    html = client.get("/").text
    # Not the personal projects of others: they are on /projects (R5).
    assert panel_projects(html) == [(f"/projects/{ids['owner']}", "Personal", "1"),
                                    (f"/projects/{ids['finance']}", "Finance", "1")]
    panel = Page(sidebar(html))
    assert texts(panel.find("a", href="/projects#new")) == ["New project"]


def test_the_panel_marks_the_current_page(client, world):
    people, ids = world
    sign_in(client, people["mia"])

    def current(path):
        return [e.attrs["href"] for e in Page(sidebar(client.get(path).text)).find("a")
                if e.attrs.get("aria-current") == "page"]

    assert current("/") == ["/"]
    assert current(f"/projects/{ids['finance']}") == [f"/projects/{ids['finance']}"]
    assert current("/projects") == ["/projects"]
    assert current(f"/workflows/{ids['Invoices']}") == []


def test_the_panel_shows_twelve_projects_and_then_all_projects(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        for number in range(13):
            projects.create_team(db, people["owner"], name=f"Team {number:02d}", color="#5fd0ae", description="")
    sign_in(client, people["owner"])
    html = client.get("/").text
    shown = panel_projects(html)
    assert len(shown) == 12
    assert [name for _href, name, _count in shown][:3] == ["Personal", "Finance", "Team 00"]
    assert texts(Page(sidebar(html)).find("a", href="/projects")) == ["All projects"]


def test_the_panel_is_on_every_signed_in_page(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    for path in ("/account", "/no-such-page", f"/workflows/{ids['Invoices']}"):
        assert len(panel_projects(client.get(path).text)) == 2, path


def test_the_panel_follows_the_language(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    use_language(client, "cs")
    html = client.get("/").text
    assert panel_projects(html)[0][1] == "Osobní"
    panel = Page(sidebar(html))
    assert "Přehled" in texts(panel.find("a", href="/")) and texts(panel.find(cls="menu-heading")) == ["Projekty"]
    assert texts(panel.find("a", href="/projects")) == ["Všechny projekty"]


# --- changes of team projects -------------------------------------------------------------------

def post(client, path: str, data: dict, token_from: str = "/"):
    return client.post(path, data={"csrf_token": form_token(client, token_from), **data})


def test_an_admin_creates_a_team_project(client, world):
    people, _ids = world
    database = client.app.state.database
    sign_in(client, people["admin"])
    before = last_event(database)
    response = post(client, "/projects", {"project_name": " Marketing ", "project_color": "#c2a2ff",
                                          "project_description": "Campaigns"})
    with database.session() as db:
        created = db.scalar(select(Project).where(Project.name == "Marketing"))
        assert (created.color, created.description, created.owner_user_id) == ("#c2a2ff", "Campaigns",
                                                                               people["admin"].id)
    assert (response.status_code, response.headers["location"]) == (303, f"/projects/{created.id}?saved=project_created")
    events = events_after(database, before)
    assert [(e[0], e[1], e[3]) for e in events] == [("project.created", people["admin"].id, str(created.id))]
    toast = Page(client.get(response.headers["location"]).text).toasts()
    assert len(toast) == 1 and "Project created." in toast[0].text


def test_the_new_project_form_is_only_for_owners_and_admins(client, world):
    people, _ids = world
    sign_in(client, people["admin"])
    page = page_of(client, "/projects")
    section = page.by_id("new")
    assert section is not None and "reveal" in section.classes()
    assert page.find("form", action="/projects") and page.field_named("project_name").attrs.get("maxlength") == "100"
    color = page.field_named("project_color")
    with client.app.state.database.session() as db:
        offered = projects.suggest_color(db, db.get(User, people["admin"].id))
    assert (color.tag, color.attrs.get("type"), color.attrs.get("value")) == ("input", "color", offered)
    assert [texts([label]) for label in page.find("label") if label.attrs.get("for") == "field-project_color"] == \
        [["Color"]]
    assert page.described_by(color) == "Pick any color."
    [preview] = [e for e in page.elements if "data-color-preview" in e.attrs]
    assert preview.attrs.get("data-color-preview") == "field-project_color" and "hidden" in preview.attrs
    sign_in(client, people["mia"])  # a member makes team projects too, and owns them (the owner, 3. 12.)
    page = page_of(client, "/projects")
    assert page.by_id("new") is not None and page.find("form", action="/projects", method="post")
    made = post(client, "/projects", {"project_name": "Mine", "project_color": "#a39fad", "project_description": ""})
    assert made.status_code == 303
    with client.app.state.database.session() as db:
        project = db.scalar(select(Project).where(Project.name == "Mine"))
        assert project.kind == "team" and roles.effective_role(db, db.get(User, people["mia"].id), project) == "owner"


@pytest.mark.parametrize(("data", "field", "message"), [
    ({"project_name": "   "}, "project_name", "Enter a name."),
    ({"project_name": "x" * 101}, "project_name", "The name can have at most 100 characters."),
    ({"project_name": "FINANCE"}, "project_name", "A project with this name exists already."),
    ({"project_color": "pink"}, "project_color", "Choose a color."),
    ({"project_color": "grey"}, "project_color", "Choose a color."),
    ({"project_description": "x" * 501}, "project_description", "The description can have at most 500 characters."),
])
def test_a_refused_new_project_shows_the_problem_at_its_field(client, world, data, field, message):
    people, _ids = world
    database = client.app.state.database
    sign_in(client, people["admin"])
    before = last_event(database)
    response = post(client, "/projects", {"project_name": "Ops", "project_color": "#5fd0ae",
                                          "project_description": "", **data})
    assert response.status_code == 422
    page = Page(response.text)
    assert texts(page.find("h1")) == ["Projects"]
    section = page.by_id("new")
    assert "is-open" in section.classes()  # shown without the address #new
    target = page.field_named(field)
    assert target.attrs.get("aria-invalid") == "true"
    assert message in page.described_by(target)
    assert message in texts(page.find(cls="problems"))[0]
    if field != "project_name":
        assert page.field_named("project_name").attrs.get("value") == "Ops"  # typed values come back
    page.assert_in_page_links_land()
    assert events_after(database, before) == []
    assert inline_problems(response.text) == []


def test_twelve_projects_made_with_the_offered_colours_all_differ_by_20_degrees(client, world):
    """Nobody has to pick: the form offers each new project a hue far from those of the others."""
    people, _ids = world
    sign_in(client, people["admin"])
    for number in range(12):
        offered = page_of(client, "/projects").field_named("project_color").attrs.get("value")
        response = post(client, "/projects", {"project_name": f"Team {number:02d}", "project_color": offered,
                                              "project_description": ""})
        assert response.status_code == 303, number
    with client.app.state.database.session() as db:
        colors = list(db.scalars(select(Project.color).where(Project.kind == "team")))
    assert len(colors) == 13 and len(set(colors)) == 13  # Finance and the twelve
    assert smallest_distance(colors) >= 20


def test_an_admin_changes_a_team_project(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["admin"])
    page = page_of(client, f"/projects/{ids['finance']}")
    assert page.by_id("edit") and page.find("a", href="#edit") and page.find("a", href="#delete")
    assert page.field_named("project_name").attrs.get("value") == "Finance"
    before = last_event(database)
    response = post(client, f"/projects/{ids['finance']}", {"project_name": "Money", "project_color": "#f07a7a",
                                                           "project_description": "Money"})
    assert (response.status_code, response.headers["location"]) == (303, f"/projects/{ids['finance']}?saved=project_saved")
    assert [e[0] for e in events_after(database, before)] == ["project.renamed", "project.updated"]
    page = page_of(client, response.headers["location"])
    assert texts(page.find("h1")) == ["Money"] and "pc-f07a7a" in page.find(cls="tile-large")[0].classes()
    assert page.field_named("project_color").attrs.get("value") == "#f07a7a"
    assert "Project saved." in page.toasts()[0].text
    before = last_event(database)
    again = post(client, f"/projects/{ids['finance']}", {"project_name": "Money", "project_color": "#f07a7a",
                                                        "project_description": "Money"})
    assert again.status_code == 303 and events_after(database, before) == []  # no change, no record
    assert again.headers["location"] == f"/projects/{ids['finance']}?saved=nothing_changed"


def test_a_refused_project_change_shows_the_problem_at_its_field(client, world):
    people, ids = world
    sign_in(client, people["admin"])
    response = post(client, f"/projects/{ids['finance']}", {"project_name": "", "project_color": "#7db2ff",
                                                           "project_description": "Typed"})
    assert response.status_code == 422
    page = Page(response.text)
    assert texts(page.find("h1")) == ["Finance"]  # the stored name, not the refused one
    assert "is-open" in page.by_id("edit").classes()
    assert page.field_named("project_name").attrs.get("aria-invalid") == "true"
    assert "Typed" in page.field_named("project_description").text
    assert row_names(page) == ["Invoices"]
    assert inline_problems(response.text) == []


def test_the_project_forms_come_back_to_the_list_as_it_was(client, world):
    """Edit project and Delete project carry the list's address (next, kept by overview.js while
    one filters): a refused change or delete shows the list filtered as before, a saved change
    goes back to it with the toast; only the project's own page counts as such an address."""
    people, ids = world
    sign_in(client, people["admin"])
    here = f"/projects/{ids['finance']}?q=in&sort=name"
    page = page_of(client, here)
    for form_id, action in (("edit", f"/projects/{ids['finance']}"),):
        form = page.find("form", action=action)[0]
        nexts = [e for e in page.find("input", name="next") if e.inside("form") is form]
        assert len(nexts) == 1 and nexts[0].attrs.get("value") == here and "data-list-next" in nexts[0].attrs
    refused = post(client, f"/projects/{ids['finance']}", {"project_name": "", "project_color": "#7db2ff",
                                                          "project_description": "", "next": here})
    shown = Page(refused.text)
    assert refused.status_code == 422 and shown.find(id="workflow-list")[0].attrs.get("data-here") == here
    assert shown.field_named("q").attrs.get("value") == "in" and marked(shown, "sort") == ["name"]
    refused_delete = post(client, f"/projects/{ids['finance']}/delete", {"next": here})
    assert refused_delete.status_code == 422
    assert Page(refused_delete.text).find(id="workflow-list")[0].attrs.get("data-here") == here
    saved = post(client, f"/projects/{ids['finance']}", {"project_name": "Money", "project_color": "#7db2ff",
                                                        "project_description": "Money", "next": here})
    assert saved.headers["location"] == here + "&saved=project_saved"
    elsewhere = post(client, f"/projects/{ids['finance']}", {"project_name": "Cash", "project_color": "#7db2ff",
                                                            "project_description": "Money", "next": "/?q=in"})
    assert elsewhere.headers["location"] == f"/projects/{ids['finance']}?saved=project_saved"


def test_a_personal_project_cannot_be_changed_or_deleted(client, world):
    people, ids = world
    sign_in(client, people["owner"])
    for path in (f"/projects/{ids['mia']}", f"/projects/{ids['mia']}/delete"):
        response = post(client, path, {"project_name": "Mine", "project_color": "#a39fad", "project_description": ""})
        assert response.status_code == 422, path
        page = Page(response.text)
        assert texts(page.find("h1")) == ["Personal: Mia"], path
        assert page.find(cls="problems"), path


@pytest.mark.parametrize("role", ["viewer", "editor"])
def test_a_member_below_owner_cannot_change_or_delete_a_team_project(client, world, role):
    """A member sees Finance, but only an owner of the project changes or deletes it (R4): the 403
    page says why and whom to ask (R5), in the reader's language, and nothing changes."""
    people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["mia"], role)
    sign_in(client, people["mia"])
    before = last_event(database)
    for language, sentence in (("en", "You don't have permission for this in the project. Ask the project's owner."),
                               ("cs", "Na tohle nemáš v projektu oprávnění. Požádej vlastníka projektu.")):
        use_language(client, language)
        for path in (f"/projects/{ids['finance']}", f"/projects/{ids['finance']}/delete"):
            response = post(client, path, {"project_name": "Mine", "project_color": "#a39fad",
                                           "project_description": ""})
            assert response.status_code == 403, path
            page = Page(response.text)
            assert texts(page.find("p", cls="error-text")) == [sentence], path
            assert page.find("div", cls="sidebar"), path
    assert [event for event in events_after(database, before) if event[0].startswith("project.")] == []
    with database.session() as db:
        assert db.get(Project, ids["finance"]).name == "Finance"


def test_an_owner_of_the_project_changes_it_without_being_an_admin(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    response = post(client, f"/projects/{ids['finance']}", {"project_name": "Finance", "project_color": "#f07a7a",
                                                            "project_description": "Money"})
    assert (response.status_code, response.headers["location"]) == \
        (303, f"/projects/{ids['finance']}?saved=project_saved")
    assert [(e[0], e[1]) for e in events_after(database, before)] == [("project.updated", people["mia"].id)]


def test_a_project_with_workflows_is_not_deleted(client, world):
    people, ids = world
    sign_in(client, people["admin"])
    page = page_of(client, f"/projects/{ids['finance']}")
    delete_card = page.by_id("delete")
    assert "Move or delete its workflows first." in " ".join(delete_card.text.split())
    assert not page.find("form", action=f"/projects/{ids['finance']}/delete")
    response = post(client, f"/projects/{ids['finance']}/delete", {})
    assert response.status_code == 422
    assert "Move or delete its workflows first." in texts(Page(response.text).find(cls="problems"))[0]


def test_an_empty_team_project_is_deleted(client, world):
    people, _ids = world
    database = client.app.state.database
    with database.session() as db:
        empty = projects.create_team(db, people["owner"], name="Empty", color="#a39fad", description="").id
    sign_in(client, people["admin"])
    page = page_of(client, f"/projects/{empty}")
    form = page.find("form", action=f"/projects/{empty}/delete")
    dialog = page.by_id("delete")
    assert len(form) == 1 and form[0].inside("dialog") is dialog
    assert texts([b for b in page.find("button", cls="danger") if b.inside("dialog") is dialog]) == ["Delete project"]
    before = last_event(database)
    response = post(client, f"/projects/{empty}/delete", {})
    assert (response.status_code, response.headers["location"]) == (303, "/projects?saved=project_deleted")
    assert [e[0] for e in events_after(database, before)] == ["project.trashed"]
    with database.session() as db:
        assert db.get(Project, empty).deleted_at is not None  # in the trash
        # its members stay with it in the trash, for a restore (design of the trash, T3)
        assert db.scalar(select(ProjectMember).where(ProjectMember.project_id == empty)) is not None
    assert "Project moved to the trash." in Page(client.get(response.headers["location"]).text).toasts()[0].text


@pytest.mark.parametrize("path", ["/projects", "/projects/{finance}", "/projects/{finance}/delete"])
def test_a_project_change_without_its_csrf_token_is_refused(client, world, path):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["admin"])
    before = last_event(database)
    response = client.post(path.format(**ids), data={"csrf_token": "forged", "project_name": "Forged",
                                                     "project_color": "#a39fad", "project_description": ""})
    assert response.status_code == 403
    assert events_after(database, before) == []


# --- toasts and inline code ---------------------------------------------------------------------

def test_a_save_that_changes_nothing_says_so_as_information(client, world):
    """A save of a workflow or a project that changes nothing (the same details, a move to its own
    project) records nothing and says so: "Nothing changed.", an information, not a success."""
    people, _ids = world
    sign_in(client, people["mia"])
    toasts = Page(client.get("/?saved=nothing_changed").text).toasts()
    assert len(toasts) == 1 and "toast-info" in toasts[0].classes() and "Nothing changed." in toasts[0].text
    assert "toast-success" in Page(client.get("/?saved=workflow_saved").text).toasts()[0].classes()


@pytest.mark.parametrize("code", ["workflow_created", "workflow_saved", "workflow_duplicated", "workflow_moved",
                                  "workflow_deleted", "project_created", "project_saved", "project_deleted",
                                  "nothing_changed"])
def test_every_save_of_workflows_and_projects_has_its_toast_in_both_languages(client, world, code):
    from flowyard.web import forms

    people, _ids = world
    sign_in(client, people["mia"])
    for language in ("en", "cs"):
        use_language(client, language)
        toasts = Page(client.get(f"/?saved={code}").text).toasts()
        assert len(toasts) == 1, (code, language)
        assert i18n.translate(forms.SAVED_MESSAGES[code], language) in toasts[0].text
    assert i18n.translate(forms.SAVED_MESSAGES[code], "cs") != forms.SAVED_MESSAGES[code]


@pytest.mark.parametrize("language", ["en", "cs"])
def test_no_page_of_workflows_or_projects_has_inline_code(client, world, language):
    people, ids = world
    sign_in(client, people["owner"])
    use_language(client, language)
    paths = ["/", "/?q=nothing", f"/?project={ids['finance']}", "/projects", f"/projects/{ids['finance']}",
             f"/projects/{ids['owner']}", f"/projects/{ids['mia']}", f"/workflows/{ids['Invoices']}",
             f"/workflows/{ids['Notes']}", "/?fragment=list", "/?saved=workflow_created"]
    for path in paths:
        response = client.get(path)
        assert response.status_code == 200, path
        assert f'<html lang="{language}"' in response.text or path == "/?fragment=list", path
        assert inline_problems(response.text) == [], path
    refused = post(client, "/projects", {"project_name": "", "project_color": "x", "project_description": ""})
    assert refused.status_code == 422 and inline_problems(refused.text) == []


def test_czech_texts_of_the_overview(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    use_language(client, "cs")
    page = page_of(client, "/")
    assert texts(page.find("h1")) == ["Přehled"]
    assert texts(page.find("p", cls="subtitle")) == ["Všechna workflow ze všech projektů, ke kterým máš přístup."]
    assert texts(page.find("button", cls="filter-button")) == ["Filtrovat"]
    assert texts(page.find(cls="list-count")) == ["2 workflow"]
    assert "Upraveno právě teď, Mia" in " ".join(texts(page.find("li", cls="workflow-row")))
    assert options_of(page, "sort") == [("updated", "Naposledy upravené"), ("name", "Podle názvu"),
                                        ("created", "Nejnovější")]
    assert re.search(r"Produkce: nenasazeno", " ".join(texts(page.find(cls="env-pill"))))


# --- when something happened --------------------------------------------------------------------

NOW = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(("ago", "english", "czech"), [
    (timedelta(seconds=30), "just now", "právě teď"),
    (timedelta(seconds=-5), "just now", "právě teď"),  # a clock a little ahead
    (timedelta(minutes=5), "5 min ago", "před 5 min"),
    (timedelta(hours=3, minutes=59), "3 h ago", "před 3 h"),
    (timedelta(hours=30), "yesterday", "včera"),
    (timedelta(days=2), "2 days ago", "před 2 dny"),
    (timedelta(days=5), "5 days ago", "před 5 dny"),
    (timedelta(days=29), "29 days ago", "před 29 dny"),
    (timedelta(days=45), "on 2026-10-12", "12. 10. 2026"),
])
def test_when_something_happened(ago, english, czech):
    from flowyard.web.overview import relative_time

    for language, expected in (("en", english), ("cs", czech)):
        with i18n.language(language):
            assert relative_time(NOW - ago, UTC, NOW) == expected, language


# --- overview.js --------------------------------------------------------------------------------

OVERVIEW_JS = Path(flowyard.__file__).resolve().parent / "static" / "js" / "overview.js"


def test_overview_js_redraws_the_list_and_app_js_runs_the_menus_of_the_rows(client):
    """What the script binds to: the filter form, the list and its live region, the fragment, the
    address (replaceState) and 300 ms after the last key. The menu of a row, with the arrow keys,
    Home, End, Escape and Tab, is app.js's, for every page with rows (Settings too). The browser
    walk-through checks the behaviour itself."""
    response = client.get("/static/js/overview.js")
    assert response.status_code == 200 and "javascript" in response.headers["content-type"]
    source = OVERVIEW_JS.read_text(encoding="utf-8")
    assert source.splitlines()[0] == "// SPDX-License-Identifier: AGPL-3.0-or-later"
    for hook in ("data-filters", "data-list", "data-list-status", "data-list-count", "data-list-next", "data-here",
                 '"fragment"', '"list"', "300", "history.replaceState", "DOMParser", "list-error", "is-loading",
                 "aria-busy", "template[data-tag-options]", '"changed"', '"project"'):
        assert hook in source, hook
    menus = (OVERVIEW_JS.parent / "app.js").read_text(encoding="utf-8")
    for hook in ("data-menu-button", "aria-expanded", '"ArrowDown"', '"ArrowUp"', '"Home"', '"End"', '"Escape"',
                 '"Tab"', "menuitem"):
        assert hook in menus and hook not in source, hook
    assert "innerHTML" not in source and "eval(" not in source and "confirm(" not in source
    assert "import " not in source


# --- All workflows / Mine (owners and admins of the instance, P4) --------------------------------

def test_an_admin_shows_only_the_workflows_of_projects_they_own(client, world):
    people, ids = world
    add_workflows(client, people["admin"], ids["admin"], "Adam's report")
    sign_in(client, people["admin"])
    assert sorted(row_names(page_of(client, "/"))) == ["Adam's report", "Invoices"]
    mine = page_of(client, "/?mine=1")
    assert row_names(mine) == ["Adam's report"]
    shown = [option for option in mine.find("option") if option.inside("select", name="mine")]
    assert [(o.attrs.get("value"), "selected" in o.attrs) for o in shown] == [("", False), ("1", True)]
    fragment = client.get("/?mine=1&fragment=list").text
    assert "Adam&#39;s report" in fragment or "Adam's report" in fragment
    assert "Invoices" not in fragment


def test_the_owner_of_the_instance_too(client, world):
    people, _ids = world
    with client.app.state.database.session() as db:
        ops = projects.create_team(db, db.get(User, people["admin"].id), name="Ops", color="#5fd0ae", description="")
        workflows.create(db, db.get(User, people["admin"].id), name="Backups", project_id=ops.id)
    sign_in(client, people["owner"])
    assert sorted(row_names(page_of(client, "/"))) == ["Backups", "Invoices", "Plan"]
    assert sorted(row_names(page_of(client, "/?mine=1"))) == ["Invoices", "Plan"]  # Finance: an owner as its founder


def test_a_member_has_no_such_choice(client, world):
    people, _ids = world
    sign_in(client, people["otto"])
    page = page_of(client, "/?mine=1")
    assert not [option for option in page.find("option") if option.inside("select", name="mine")]
    assert row_names(page) == ["List"]
    sign_in(client, people["mia"])
    assert sorted(row_names(page_of(client, "/?mine=1"))) == ["Invoices", "Notes"]  # the choice changes nothing


def test_mine_stays_in_the_pages_of_the_list(client, world):
    people, ids = world
    add_workflows(client, people["admin"], ids["admin"], *[f"Flow {n:02d}" for n in range(workflows.PAGE_SIZE + 1)])
    sign_in(client, people["admin"])
    page = page_of(client, "/?mine=1")
    assert [a.attrs.get("href") for a in page.find("a", rel="next")] == ["/?mine=1&page=2"]


def test_mine_offers_the_tags_of_its_workflows_only(client, world):
    """Review M15: with Mine the tag select holds what Mine shows."""
    people, ids = world
    add_workflows(client, people["admin"], ids["admin"], "Adam's report", tags=("adam-only",))
    sign_in(client, people["admin"])
    offered = [o.attrs.get("value") for o in page_of(client, "/?mine=1").find("option") if o.inside("select", name="tag")]
    assert "adam-only" in offered and "money" not in offered


def test_on_a_phone_the_filters_fold_behind_a_button_that_counts_them(client):
    """The review of the GUI, 4. 12.: the search shows, the other filters behind Filters (CSS only: a checkbox and its
    label), which says how many are chosen."""
    people, ids = build(client.app.state.database)
    sign_in(client, people["owner"])
    page = client.get("/").text
    assert 'class="sr-only filters-toggle"' in page and 'for="filters-more"' in page
    chosen = client.get(f"/?project={ids['finance']}").text
    assert '<span data-filters-count> (1)</span>' in chosen and "data-filters-count></span>" in page


def test_a_project_s_vault_key_is_a_dialog_of_its_own(client):
    """The review of the GUI, 4. 12.: no longer above the search, but a dialog from the head of the page (an editor
    may copy it too, not only an owner, who edits the project)."""
    people, ids = build(client.app.state.database)
    sign_in(client, people["owner"])
    page = client.get(f"/projects/{ids['finance']}").text
    assert 'id="secret-key"' in page and 'data-dialog="secret-key"' in page
    assert 'class="project-secret-key"' not in page


def test_the_list_asks_as_many_questions_for_forty_workflows_as_for_ten(client, world):
    """Audit of 24. 12. 2026: whether a version's author is gone read the whole content of every workflow of the page, with a
    question each; a page of a hundred large workflows was two hundred of them."""
    from sqlalchemy import event

    people, ids = world
    sign_in(client, people["mia"])
    database = client.app.state.database

    def asked():
        statements = []
        hook = lambda *given: statements.append(given[2])  # noqa: E731
        event.listen(database.engine, "before_cursor_execute", hook)
        try:
            assert client.get("/?per=100").status_code == 200
        finally:
            event.remove(database.engine, "before_cursor_execute", hook)
        return len(statements)

    add_workflows(client, people["mia"], ids["mia"], *(f"W{number}" for number in range(10)))
    before = asked()
    add_workflows(client, people["mia"], ids["mia"], *(f"V{number}" for number in range(30)))
    assert asked() == before
