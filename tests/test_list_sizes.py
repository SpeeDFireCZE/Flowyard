# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pages of the list of workflows (plan 50; the owner, 5. 12.): 5, 10, 25, 50 or 100 a page chosen at the
bottom of the list, 10 by default, in the address (per) and remembered by the browser (a cookie)."""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from flowyard import workflows
from flowyard.web import overview
from tests._world import API, build, sign_in
from tests.test_overview_pages import add_workflows, page_of, row_names, texts

NAMES = [f"Q{number:02d}" for number in range(1, 13)]  # twelve, found by the search "q"


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    add_workflows(client, people["owner"], ids["owner"], *NAMES)
    sign_in(client, people["owner"])
    return people, ids


def test_ten_a_page_by_default(client, world):
    page = page_of(client, "/?q=q&sort=name")
    assert row_names(page) == NAMES[:10] and texts(page.find(cls="pager-status")) == ["Page 1 of 2"]


@pytest.mark.parametrize(("per", "shown", "pages"), [("5", 5, 3), ("25", 12, 1), ("100", 12, 1)])
def test_a_size_from_the_address(client, world, per, shown, pages):
    page = page_of(client, f"/?q=q&sort=name&per={per}")
    assert len(row_names(page)) == shown
    assert texts(page.find(cls="pager-status")) == ([f"Page 1 of {pages}"] if pages > 1 else [])


@pytest.mark.parametrize("per", ["7", "x", "1000", "-5", "0", "9" * 5000])
def test_a_size_not_offered_is_the_default(client, world, per):
    assert len(row_names(page_of(client, f"/?q=q&per={per}"))) == 10


def test_the_pages_carry_the_size_and_the_filters(client, world):
    page = page_of(client, "/?q=q&sort=name&per=5")
    [following] = page.find("a", rel="next")
    assert parse_qs(urlsplit(following.attrs["href"]).query) == {"q": ["q"], "sort": ["name"], "per": ["5"], "page": ["2"]}
    assert row_names(page_of(client, following.attrs["href"])) == NAMES[5:10]


def test_the_choice_at_the_bottom_is_a_field_of_the_filters(client, world):
    """One form: the size goes with the search, the project, the tag and the order, and a new size starts at the
    first page (the filters' form has no page)."""
    page = page_of(client, "/?q=q&sort=name&per=5&page=2")
    [filters] = page.find("form", id="list-filters")
    assert filters.attrs.get("method") == "get" and filters.attrs.get("action") == "/"
    assert not [field for field in page.find("input") if field.attrs.get("name") == "page"]
    [select] = page.find("select", name="per")
    assert select.attrs.get("form") == "list-filters"
    options = [option for option in page.find("option") if option.inside("select", name="per")]
    assert [option.attrs["value"] for option in options] == ["5", "10", "25", "50", "100"]
    assert [option.attrs["value"] for option in options if "selected" in option.attrs] == ["5"]
    [show] = page.find("button", cls="pager-size-show")  # without JavaScript the choice needs a button
    assert show.attrs.get("form") == "list-filters" and show.attrs.get("type") == "submit"


def test_the_browser_remembers_the_choice(client, world):
    answer = client.get("/?q=q&per=25")
    assert answer.status_code == 200 and client.cookies.get(overview.SIZE_COOKIE) == "25"
    assert len(row_names(page_of(client, "/?q=q"))) == 12  # no per: the remembered 25
    for kept in [cookie for cookie in client.cookies.jar if cookie.name == overview.SIZE_COOKIE]:
        client.cookies.jar.clear(kept.domain, kept.path, kept.name)
    client.cookies.set(overview.SIZE_COOKIE, "7")  # a value not offered: the default
    assert len(row_names(page_of(client, "/?q=q"))) == 10


def test_a_short_list_shows_the_choice_without_pages(client, world):
    page = page_of(client, "/?q=q01")
    assert row_names(page) == ["Q01"] and not page.find("select", name="per")  # nothing to choose
    page = page_of(client, "/?q=q&per=25")
    assert page.find("select", name="per") and not page.find("a", rel="next") and not page.find(cls="pager-status")


def test_a_project_s_page_pages_so_too(client, world):
    people, ids = world
    page = page_of(client, f"/projects/{ids['owner']}?q=q&per=5")
    assert len(row_names(page)) == 5
    [filters] = page.find("form", id="list-filters")
    assert filters.attrs.get("action") == f"/projects/{ids['owner']}" and page.find("select", name="per")


def test_the_api_pages_as_before(client, world, monkeypatch):
    """The API's pages are its own (50, or what a test sets), whatever the list's address or the browser chose."""
    assert workflows.PAGE_SIZE == 50
    client.cookies.set(overview.SIZE_COOKIE, "5")
    monkeypatch.setattr(workflows, "PAGE_SIZE", 7)
    answer = client.get("/api/v1/workflows?q=q", headers=API)
    assert answer.status_code == 200 and len(answer.json()["items"]) == 7


def test_back_to_the_default_size_over_a_remembered_one(client, world):
    """The review of plan 50 (I-2): after 25, choosing 10 again shows 10 and the browser remembers 10."""
    assert client.get("/?q=q&per=25").status_code == 200
    page = page_of(client, "/?q=q&per=10")
    assert len(row_names(page)) == 10 and client.cookies.get(overview.SIZE_COOKIE) == "10"
    assert "per=" not in [div for div in page.find("div") if div.attrs.get("data-here") is not None][0].attrs["data-here"]


def test_the_script_sends_the_size_it_shows_and_keeps_the_focus_on_it():
    """The review of plan 50 (I-2, I-3): overview.js sends `per` always (the server leaves the default out of the
    address), and puts the focus back on the size after it redraws the list."""
    from pathlib import Path

    import flowyard
    script = (Path(flowyard.__file__).resolve().parent / "static" / "js" / "overview.js").read_text(encoding="utf-8")
    assert 'name === "per"' not in script and "data-default" not in script
    assert "list-size" in script and ".focus()" in script
