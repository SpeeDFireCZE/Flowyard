# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Groups (design of users and API keys, section 5): the groups as cards with their name,
description, number of members and "May have API keys of their own"; the dialogs New group, Edit,
Members (add through a choice of the users, remove) and Delete. Only the owners and admins of the
instance change groups; every form comes back to the section with a toast.

The people are those of tests/test_settings_users.py; Support holds Otto and may have API keys,
"Cafe" with an accent on its e holds nobody."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from flowyard.models import Group, GroupMember
from tests._world import last_event, sign_in
from tests.test_forms import Page
from tests.test_settings_users import (actions_after, assert_dialogs_sound, build_settings_world, open_dialogs,
                                       page_of, post, redirected, text_of)


@pytest.fixture
def world(client):
    database = client.app.state.database
    people, ids = build_settings_world(database)
    with database.session() as db:
        support = Group(name="Support", name_key="support", description="Helpdesk", may_have_api_keys=True)
        cafe = Group(name="Café", name_key="cafe", description="")
        db.add_all([support, cafe])
        db.flush()
        db.add(GroupMember(group_id=support.id, user_id=people["otto"].id))
        ids["support"], ids["cafe"] = support.id, cafe.id
    return people, ids


def groups_page(client, person) -> Page:
    sign_in(client, person)
    return page_of(client, "/settings?section=groups")


def stored_group(database, group_id: int) -> tuple | None:
    with database.session() as db:
        group = db.get(Group, group_id)
        return None if group is None else (group.name, group.description, group.may_have_api_keys)


def members_of(database, group_id: int) -> set[int]:
    with database.session() as db:
        return set(db.scalars(select(GroupMember.user_id).where(GroupMember.group_id == group_id)))


def test_the_groups_are_cards_with_their_members_and_api_keys(client, world):
    people, ids = world
    page = groups_page(client, people["admin"])
    cards = page.find("section", cls="group-card")
    assert [text_of([e for e in page.find("h3") if card in e.parents][0]) for card in cards] == ["Café", "Support"]
    support, cafe = text_of(page.by_id(f"group-{ids['support']}")), text_of(page.by_id(f"group-{ids['cafe']}"))
    assert "Helpdesk" in support and "1 member" in support and "May have API keys of their own" in support
    assert "0 members" in cafe and "May have API keys" not in cafe
    assert "2 groups" in text_of(page.find("section", id="groups")[0])
    for key in ("support", "cafe"):
        for action in ("edit", "delete"):
            assert page.by_id(f"group-{ids[key]}-{action}") is not None, (key, action)
        # Members draws its choice of every account only on the group's own address (left from TODO)
        assert page.by_id(f"group-{ids[key]}-members") is None
        assert page.find("a", href=f"/settings?section=groups&group={ids[key]}#group-{ids[key]}-members")
    typed = assert_dialogs_sound(page, "groups")
    assert typed == {"new-group", f"group-{ids['support']}-edit", f"group-{ids['cafe']}-edit"}


def test_without_groups_the_section_says_what_they_are_for(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        for key in ("support", "cafe"):
            db.delete(db.get(Group, ids[key]))
    page = groups_page(client, people["owner"])
    empty = page.find(cls="empty-state")
    assert len(empty) == 1 and "There is no group yet." in text_of(empty[0])
    assert "new-group" in {d.attrs.get("id") for d in page.find("dialog")}


def test_a_new_group_is_created_and_a_taken_name_comes_back_in_its_dialog(client, world):
    people, _ids = world
    database = client.app.state.database
    sign_in(client, people["admin"])
    last = last_event(database)
    response = post(client, "/settings/groups", {"name": "Finance team", "description": "Money people",
                                                 "may_have_api_keys": "1"})
    assert redirected(response, "/settings?section=groups&saved=group_created")
    with database.session() as db:
        group = db.scalar(select(Group).where(Group.name == "Finance team"))
        assert (group.description, group.may_have_api_keys) == ("Money people", True)
    assert actions_after(database, last) == ["group.created"]
    response = post(client, "/settings/groups", {"name": "SUPPORT", "description": "Again"})
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == ["new-group"]
    name = page.by_id("field-name")
    assert name.attrs.get("value") == "SUPPORT" and "A group with this name exists already." in page.described_by(name)
    assert page.by_id("field-description").text == "Again"
    page.assert_in_page_links_land()


def test_a_group_is_edited_and_a_save_without_change_says_so(client, world):
    people, ids = world
    database = client.app.state.database
    support = ids["support"]
    sign_in(client, people["owner"])
    page = page_of(client, "/settings?section=groups")
    edit = page.by_id(f"group-{support}-edit")
    flag = [e for e in page.find("input", type="checkbox", name="may_have_api_keys") if e.inside("dialog") is edit]
    assert len(flag) == 1 and "checked" in flag[0].attrs
    assert page.by_id(f"field-name-{support}").attrs.get("value") == "Support"
    assert redirected(post(client, f"/settings/groups/{support}", {"name": "Support", "description": "Helpdesk",
                                                                   "may_have_api_keys": "1"}),
                      "/settings?section=groups&saved=nothing_changed")
    assert redirected(post(client, f"/settings/groups/{support}", {"name": "Help", "description": "Helpdesk"}),
                      "/settings?section=groups&saved=group_saved")
    assert stored_group(database, support) == ("Help", "Helpdesk", False)
    response = post(client, f"/settings/groups/{support}", {"name": "café", "description": ""})
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == [f"group-{support}-edit"]
    field = page.by_id(f"field-name-{support}")
    assert field.attrs.get("value") == "café" and field.attrs.get("aria-invalid") == "true"
    page.assert_in_page_links_land()


def test_the_members_dialog_adds_and_removes_people(client, world):
    people, ids = world
    database = client.app.state.database
    support = ids["support"]
    sign_in(client, people["admin"])
    page = page_of(client, f"/settings?section=groups&group={support}")
    dialog = page.by_id(f"group-{support}-members")
    assert "Otto" in text_of(dialog) and people["otto"].email in text_of(dialog)
    choice = page.by_id(f"field-user_id-{support}")
    assert choice.inside("dialog") is dialog
    offered = [e.attrs.get("value") for e in page.find("option") if choice in e.parents]
    assert str(people["otto"].id) not in offered and str(people["mia"].id) in offered
    removes = [f for f in page.find("form", method="post") if f.inside("dialog") is dialog
               and (f.attrs.get("action") or "").endswith("/remove")]
    assert [f.attrs.get("action") for f in removes] == [f"/settings/groups/{support}/members/{people['otto'].id}/remove"]
    assert [b.attrs.get("aria-label") for b in page.find("button") if removes[0] in b.parents] == \
        ["Remove Otto from the group"]
    assert redirected(post(client, f"/settings/groups/{support}/members", {"user_id": str(people["mia"].id)}),
                      f"/settings?section=groups&group={support}&saved=group_member_added#group-{support}-members")
    assert members_of(database, support) == {people["otto"].id, people["mia"].id}
    response = post(client, f"/settings/groups/{support}/members", {"user_id": str(people["mia"].id)})
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == [f"group-{support}-members"]
    assert "Already a member of the group." in page.described_by(page.by_id(f"field-user_id-{support}"))
    assert post(client, f"/settings/groups/{support}/members", {"user_id": "nobody"}).status_code == 422
    assert redirected(post(client, f"/settings/groups/{support}/members/{people['otto'].id}/remove"),
                      f"/settings?section=groups&group={support}&saved=group_member_removed#group-{support}-members")
    assert members_of(database, support) == {people["mia"].id}
    assert post(client, f"/settings/groups/{support}/members/{people['otto'].id}/remove").status_code == 404


def test_a_group_is_deleted_from_its_dialog(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["owner"])
    dialog = page_of(client, "/settings?section=groups").by_id(f"group-{ids['support']}-delete")
    assert "Delete the group “Support”?" in text_of(dialog)
    assert "Its members lose what the group gave them in projects" in text_of(dialog)
    assert redirected(post(client, f"/settings/groups/{ids['support']}/delete"),
                      "/settings?section=groups&saved=group_deleted")
    assert stored_group(database, ids["support"]) is None
    assert post(client, f"/settings/groups/{ids['support']}/delete").status_code == 404
    toast = page_of(client, "/settings?section=groups&saved=group_deleted").toasts()
    assert "Group deleted." in text_of(toast[0])


def test_a_member_changes_no_group(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    token_page = "/account"
    last = last_event(database)
    for path in ("/settings/groups", f"/settings/groups/{ids['support']}", f"/settings/groups/{ids['support']}/delete",
                 f"/settings/groups/{ids['support']}/members",
                 f"/settings/groups/{ids['support']}/members/{people['otto'].id}/remove"):
        response = post(client, path, {"name": "Mine", "user_id": str(people["mia"].id)}, page=token_page)
        assert response.status_code == 403, path
    assert actions_after(database, last) == []
    assert stored_group(database, ids["support"]) == ("Support", "Helpdesk", True)


def test_a_choice_of_thousands_of_digits_is_an_unknown_user(client, world):
    """A crafted user id longer than Python turns into a number gets the answer of an unknown one."""
    people, ids = world
    sign_in(client, people["admin"])
    response = post(client, f"/settings/groups/{ids['support']}/members", {"user_id": "9" * 5000})
    assert response.status_code == 422
    assert "This user does not exist." in Page(response.text).described_by(
        Page(response.text).by_id(f"field-user_id-{ids['support']}"))
    assert members_of(client.app.state.database, ids["support"]) == {people["otto"].id}
