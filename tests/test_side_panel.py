# SPDX-License-Identifier: AGPL-3.0-or-later
"""The side panel folds to a strip of icons (plan 51; the owner, 5. 12.): the instance's default in Settings →
Interface, each account's own choice in My account and by the panel's button."""
from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from flowyard import instance_settings, preferences
from flowyard.models import AuditEvent, User, UserPreference
from tests._world import build, sign_in
from tests.test_forms import Page
from tests.test_settings_users import post


@pytest.fixture
def world(client):
    return build(client.app.state.database)


# --- task 1: the choice, stored --------------------------------------------------------------------------------------

def test_expanded_unless_somebody_chose(client, world):
    people, _ids = world
    with client.app.state.database.session() as db:
        mia = db.get(User, people["mia"].id)
        assert instance_settings.sidebar_default(db) == "expanded"
        assert preferences.own(db, mia)["sidebar"] is None and preferences.look_of(db, mia)["sidebar"] == "expanded"


def test_the_instance_s_default_and_an_account_s_own_choice(client, world):
    people, _ids = world
    database = client.app.state.database
    with database.session() as db:
        owner, mia = db.get(User, people["owner"].id), db.get(User, people["mia"].id)
        instance_settings.set_sidebar_default(db, "folded", actor=owner, ip="10.0.0.1")
        assert preferences.look_of(db, mia)["sidebar"] == "folded"
        preferences.choose(db, mia, "sidebar", "expanded", ip="10.0.0.2")
        assert preferences.look_of(db, mia)["sidebar"] == "expanded" and preferences.own(db, mia)["sidebar"] == "expanded"
        preferences.choose(db, mia, "sidebar", None, ip=None)  # as the instance again
        assert preferences.own(db, mia)["sidebar"] is None and preferences.look_of(db, mia)["sidebar"] == "folded"
        with pytest.raises(ValueError):
            instance_settings.set_sidebar_default(db, "sideways", actor=owner, ip=None)
        with pytest.raises(ValueError):
            preferences.choose(db, mia, "sidebar", "sideways", ip=None)
    with database.session() as db:
        actions = [(event.action, event.details) for event in db.scalars(select(AuditEvent).order_by(AuditEvent.id))
                   if "sidebar" in event.action]
        assert actions == [("settings.sidebar_changed", {"from": "expanded", "to": "folded"}),
                           ("user.sidebar_changed", {"from": None, "to": "expanded"}),
                           ("user.sidebar_changed", {"from": "expanded", "to": None})]


def test_the_choice_goes_with_its_account(client, world):
    people, _ids = world
    database = client.app.state.database
    with database.session() as db:
        preferences.choose(db, db.get(User, people["mia"].id), "sidebar", "folded", ip=None)
    with database.session() as db:
        db.delete(db.get(User, people["mia"].id))
    with database.session() as db:
        assert db.scalars(select(UserPreference)).all() == []


# --- task 2: the pages -----------------------------------------------------------------------------------------------

def _body_classes(text: str) -> list[str]:
    return re.search(r'<body class="([^"]*)"', text).group(1).split()


def test_the_panel_folds_as_the_choice_says_and_its_button_switches_it(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    page = client.get("/")
    assert "sidebar-folded" not in _body_classes(page.text)
    [toggle] = [form for form in Page(page.text).find("form") if form.attrs.get("action") == "/account/sidebar"]
    choice = [field for field in Page(page.text).find("input") if field.inside("form", action="/account/sidebar")
              and field.attrs.get("name") == "sidebar"]
    assert [field.attrs["value"] for field in choice] == ["folded"]
    assert 'class="btn icon ghost sidebar-toggle"' in page.text and "M9 4.5v15M15.5 9.5" in page.text  # a panel, not »
    answer = post(client, "/account/sidebar", {"sidebar": "folded", "next": "/insights"}, page="/")
    assert answer.status_code == 303 and answer.headers["location"] == "/insights"
    folded = client.get("/insights")
    assert "sidebar-folded" in _body_classes(folded.text)
    found = Page(folded.text)
    assert [field.attrs["value"] for field in found.find("input") if field.inside("form", action="/account/sidebar")
            and field.attrs.get("name") == "sidebar"] == ["expanded"]
    # folded, the words stay for a screen reader and a tooltip
    links = [link for link in found.find("a") if "side-link" in link.attrs.get("class", "").split()]
    assert links and all(link.attrs.get("title") for link in links)
    assert "Insights" in folded.text


def test_my_account_chooses_and_goes_back_to_the_instance_s(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    page = client.get("/account").text
    assert 'name="sidebar"' in page and 'value="default"' in page
    assert post(client, "/account/sidebar", {"sidebar": "folded"}, page="/account").headers["location"] == \
        "/account?saved=sidebar"
    assert "sidebar-folded" in _body_classes(client.get("/").text)
    post(client, "/account/sidebar", {"sidebar": "default"}, page="/account")
    assert "sidebar-folded" not in _body_classes(client.get("/").text)
    refused = post(client, "/account/sidebar", {"sidebar": "sideways"}, page="/account")
    assert refused.status_code == 422


def test_an_admin_folds_it_for_everybody_without_a_choice(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    assert post(client, "/settings/interface/sidebar", {"sidebar": "folded"}, page="/account").status_code == 403
    sign_in(client, people["owner"])
    assert 'name="sidebar"' in client.get("/settings?section=interface").text
    answer = post(client, "/settings/interface/sidebar", {"sidebar": "folded"}, page="/settings?section=interface")
    assert answer.status_code == 303 and answer.headers["location"] == "/settings?section=interface&saved=sidebar"
    sign_in(client, people["mia"])
    assert "sidebar-folded" in _body_classes(client.get("/").text)
    refused = post(client, "/settings/interface/sidebar", {"sidebar": "x"}, page="/settings?section=interface")
    assert refused.status_code in (403, 422)


def test_folded_is_a_strip_on_a_wide_screen_only_and_the_words_stay_readable():
    """The words are hidden visually (clipped), never display:none, so a screen reader reads them; a phone keeps its
    top bar."""
    from pathlib import Path

    import flowyard
    css = (Path(flowyard.__file__).resolve().parent / "static" / "css" / "app.css").read_text(encoding="utf-8")
    wide = css.split("@media (min-width: 861px)")
    assert len(wide) > 1 and ".shell.sidebar-folded" in wide[1].split("@media")[0]
    folded = css[css.index(".sidebar-folded"):]
    assert "clip:" in folded or "clip-path" in folded
    assert not re.search(r"\.sidebar-folded [^{]*\.side-link > span[^{]*\{[^}]*display: none", css)


def test_the_page_can_fold_its_panel_in_place(client, world):
    """Review of plans 51-54, M12: with JavaScript the button folds the panel where it is (app.js), so a form half
    filled stays; the page carries what folding changes: the tooltips, the button's words and both its icons."""
    people, _ids = world
    sign_in(client, people["mia"])
    for folded in (False, True):
        if folded:
            post(client, "/account/sidebar", {"sidebar": "folded", "next": "/"}, page="/")
        found = Page(client.get("/").text)
        tipped = [one for one in found.find("a") if "data-fold-title" in one.attrs]
        assert len(tipped) >= 6
        assert all(one.attrs.get("title") == (one.attrs["data-fold-title"] if folded else None) for one in tipped)
        [button] = [one for one in found.find("button") if "sidebar-toggle" in one.attrs.get("class", "").split()]
        assert button.attrs["data-fold-words"] == "Fold the side panel"
        assert button.attrs["data-expand-words"] == "Expand the side panel"
    text = client.get("/").text
    assert 'class="fold-icon"' in text and 'class="expand-icon"' in text
