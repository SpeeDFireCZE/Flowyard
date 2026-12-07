# SPDX-License-Identifier: AGPL-3.0-or-later
"""The members of a project on its page (design of users and API keys, R4, R6 and R16, section 5):
the number of members in the head of the page opens the dialog Members, which every member reads
and an owner of the project changes: the role of each member as a choice, Remove (a dialog of its
own that asks first) and Add, a choice of a person or a group by name and of the role. A personal
project shows its owner and takes nobody else. A role below owner sees no form, and a change sent
anyway is the 403 page; the last owner of a team project stays: no other role and no Remove for it,
and a change sent anyway is refused with the problem in the summary.

The people and workflows are those of tests/_world.py: Olivia owns the instance, Adam is an
admin, Mia and Otto are members; Finance is a team project Olivia founded, with Mia as an owner
too. Support is a group with Otto in it, no member of Finance yet."""
from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from flowyard import i18n, projects
from flowyard.models import Group, GroupMember, Project, ProjectMember, User
from tests._world import build, events_after, last_event, set_role, sign_in
from tests.conftest import form_token
from tests.test_forms import Page
from tests.test_no_inline_js import inline_problems
from tests.test_settings_users import open_dialogs, text_of

ROLE_SENTENCE = "You don't have permission for this in the project. Ask the project's owner."
LAST_OWNER = "The project must keep at least one owner."


@pytest.fixture
def world(client):
    database = client.app.state.database
    people, ids = build(database)
    with database.session() as db:
        support = Group(name="Support", name_key="support", description="")
        db.add(support)
        db.flush()
        db.add(GroupMember(group_id=support.id, user_id=people["otto"].id))
        ids["support"] = support.id
    return people, ids


def page_of(client, path: str, status: int = 200) -> Page:
    response = client.get(path)
    assert response.status_code == status, (path, response.status_code)
    return Page(response.text)


def post(client, path: str, data: dict | None = None):
    return client.post(path, data={"csrf_token": form_token(client, "/"), **(data or {})})


def members_of(database, project_id: int) -> dict[str, tuple[int, str]]:
    """{name of the user or group: (id of its member row, role)} of a project, as stored."""
    with database.session() as db:
        found = {}
        for row in db.scalars(select(ProjectMember).where(ProjectMember.project_id == project_id)):
            name = db.get(User, row.user_id).name if row.user_id is not None else db.get(Group, row.group_id).name
            found[name] = (row.id, row.role)
        return found


def project_events(database, before: int) -> list[tuple]:
    return [event for event in events_after(database, before) if event[0].startswith("project.")]


def inside(page: Page, element, tag: str | None = None, **wanted: str) -> list:
    return [e for e in page.find(tag, **wanted) if element in e.parents]


def texts(elements) -> list[str]:
    return [text_of(element) for element in elements]


def options(page: Page, select) -> list[tuple[str, str]]:
    return [(option.attrs.get("value"), text_of(option)) for option in inside(page, select, "option")]


def chosen(page: Page, select) -> list[str]:
    return [option.attrs.get("value") for option in inside(page, select, "option") if "selected" in option.attrs]


def assert_members_dialogs_sound(page: Page, where: str) -> None:
    """The rules of tests/test_dialogs.py for the dialog Members and the dialogs it opens (that
    file checks every dialog of an owner's page; the rows' menus there need JavaScript): labelled
    by its heading, the cross in a form of method dialog, one foot whose last action is its only
    submit, Cancel a link to #content, closing on a click outside (nothing is typed into them),
    and each opened by a button of type button with a link in <noscript> beside it."""
    keys = [d.attrs.get("id") for d in page.find("dialog") if d.attrs.get("id", "").startswith("member")]
    assert "members" in keys, where
    for key in keys:
        dialog = page.by_id(key)
        heading = page.by_id(dialog.attrs.get("aria-labelledby") or "")
        assert heading is not None and heading.tag == "h2" and heading.inside("dialog") is dialog, (where, key)
        crosses = [b for b in page.find("button", cls="dialog-close") if b.inside("dialog") is dialog]
        assert len(crosses) == 1 and crosses[0].inside("form").attrs.get("method") == "dialog", (where, key)
        feet = [e for e in page.find(cls="dialog-foot") if e.inside("dialog") is dialog]
        assert len(feet) == 1, (where, key)
        actions = [e for e in page.elements if e.tag in ("a", "button") and feet[0] in e.parents]
        submits = [e for e in actions if e.attrs.get("type") == "submit"]
        assert not submits or (actions[-1] is submits[-1] and len(submits) == 1), (where, key)
        cancel = [e for e in page.find("a", href="#content") if e.inside("dialog") is dialog]
        assert len(cancel) == 1 and "data-dialog-close" in cancel[0].attrs, (where, key)
        assert dialog.attrs.get("closedby") == "any" and "reveal" in dialog.classes(), (where, key)
        triggers = page.find(data_dialog=key)
        assert triggers and all(t.tag == "button" and t.attrs.get("type") == "button"
                                and t.attrs.get("aria-haspopup") == "dialog" for t in triggers), (where, key)
        assert [link for link in page.find("a", href=f"#{key}") if link.inside("noscript")], (where, key)
    for button in page.find("button", cls="danger"):
        assert button.inside("dialog") is not None, where
    page.assert_in_page_links_land()


def finance_page(client, person, ids) -> Page:
    """Finance with the dialog Members as its own address draws it: with the choice of New member."""
    sign_in(client, person)
    return page_of(client, f"/projects/{ids['finance']}?members=1")


# --- the dialog -----------------------------------------------------------------------------------

def test_the_number_of_members_in_the_head_opens_the_dialog(client, world):
    people, ids = world
    page = finance_page(client, people["mia"], ids)
    subtitle = page.find("p", cls="subtitle")[0]
    buttons = inside(page, subtitle, "button", data_dialog="members")
    assert texts(buttons) == ["2 members"] and buttons[0].attrs.get("type") == "button"
    links = [link for link in inside(page, subtitle, "a", href="#members") if link.inside("noscript")]
    assert texts(links) == ["2 members"]  # without JavaScript the address shows the dialog as a card
    assert text_of(subtitle).startswith("Money · 2 members")
    dialog = page.by_id("members")
    assert dialog.tag == "dialog" and "reveal" in dialog.classes() and "dialog-wide" in dialog.classes()
    assert text_of(page.by_id("members-title")) == "Permissions of “Finance”"
    assert_members_dialogs_sound(page, "finance as an owner")


def test_an_owner_of_the_project_manages_its_members(client, world):
    """Mia owns Finance without being an admin: each member's role is a choice with its own save,
    Remove opens a dialog that asks first, and Add offers the people and groups by name."""
    people, ids = world
    database = client.app.state.database
    members = members_of(database, ids["finance"])
    page = finance_page(client, people["mia"], ids)
    dialog = page.by_id("members")
    assert texts(inside(page, dialog, cls="member-name")) == ["Mia", "Olivia"]
    for name in ("Mia", "Olivia"):
        member_id = members[name][0]
        form = page.find("form", action=f"/projects/{ids['finance']}/members/{member_id}")
        assert len(form) == 1 and form[0].inside("dialog") is dialog and form[0].attrs.get("method") == "post"
        select = page.by_id(f"field-role-{member_id}")
        assert select.attrs.get("name") == "role" and select.inside("form") is form[0]
        assert options(page, select) == [("viewer", "Viewer"), ("runner", "Runner"), ("editor", "Editor"),
                                         ("owner", "Owner")]
        assert chosen(page, select) == ["owner"]
        label = [e for e in page.find("label") if e.attrs.get("for") == f"field-role-{member_id}"]
        assert texts(label) == [f"Role of {name}"] and "sr-only" in label[0].classes()
        opener = [b for b in page.find("button", data_dialog=f"member-{member_id}-remove") if b.inside("dialog") is dialog]
        assert texts(opener) == ["Remove…"]
        # The buttons of a row name its member, for who lists the buttons of the dialog.
        assert opener[0].attrs.get("aria-label") == f"Remove {name}…"
        assert [b.attrs.get("aria-label") for b in inside(page, form[0], "button")] == [f"Change role for {name}"]
        remove = page.by_id(f"member-{member_id}-remove")
        assert text_of(page.by_id(f"member-{member_id}-remove-title")) == f"Remove “{name}” from the project?"
        form = page.find("form", action=f"/projects/{ids['finance']}/members/{member_id}/remove")
        assert len(form) == 1 and form[0].inside("dialog") is remove
        assert texts([b for b in page.find("button", cls="danger") if b.inside("dialog") is remove]) == ["Remove member"]
    add = page.find("form", action=f"/projects/{ids['finance']}/members")
    assert len(add) == 1 and add[0].inside("dialog") is dialog
    choice = page.by_id("field-member")
    assert choice.attrs.get("name") == "member" and choice.inside("form") is add[0]
    assert options(page, choice) == [("", "Choose…"), (f"user-{people['admin'].id}", "Adam"),
                                     (f"user-{people['otto'].id}", "Otto"), (f"group-{ids['support']}", "Support")]
    groups = [e.attrs.get("label") for e in inside(page, choice, "optgroup")]
    assert groups == ["People", "Groups"]
    role = page.by_id("field-new-role")
    assert role.attrs.get("name") == "role" and role.inside("form") is add[0] and chosen(page, role) == ["viewer"]
    for form in page.find("form", method="post"):
        if form.inside("dialog") in (dialog, *[page.by_id(f"member-{m[0]}-remove") for m in members.values()]):
            nexts = inside(page, form, "input", name="next")
            assert [n.attrs.get("value") for n in nexts] == [f"/projects/{ids['finance']}"], form.attrs
            assert "data-list-next" in nexts[0].attrs
    assert "Owners of the project manage its members." in text_of(page.by_id("members-text"))


def test_the_choice_of_new_members_shows_names_only_to_a_member(client, world):
    """R16: a project owner who is no admin chooses by name; the addresses stay hidden."""
    people, ids = world
    page = finance_page(client, people["mia"], ids)
    assert "@" not in text_of(page.by_id("members"))
    assert not [option for option in page.find("option") if "@" in (option.attrs.get("value") or "")]
    sign_in(client, people["admin"])
    page = page_of(client, f"/projects/{ids['finance']}?members=1")
    texts_of_options = [text for _value, text in options(page, page.by_id("field-member"))]
    assert texts_of_options[:2] == ["Choose…", f"Adam ({people['admin'].email})"]
    assert f"Otto ({people['otto'].email})" in texts_of_options and "Support" in texts_of_options


@pytest.mark.parametrize("person", ["mia", "admin"])
def test_the_choice_of_new_members_leaves_disabled_accounts_out(client, world, person):
    """Nobody adds a disabled account from the page, an admin neither (the domain would take one)."""
    people, ids = world
    with client.app.state.database.session() as db:
        db.get(User, people["otto"].id).disabled = True
    page = finance_page(client, people[person], ids)
    values = [value for value, _text in options(page, page.by_id("field-member"))]
    assert f"user-{people['otto'].id}" not in values and f"group-{ids['support']}" in values


def test_the_reader_finds_their_own_row(client, world):
    """Only the reader's own person says "(you)", not a group that happens to have the same id."""
    people, ids = world
    with client.app.state.database.session() as db:
        twin = Group(id=people["mia"].id, name="Twin", name_key="twin", description="")
        db.add(twin)
        db.flush()
        db.add(ProjectMember(project_id=ids["finance"], group_id=twin.id, role="viewer"))
    page = finance_page(client, people["mia"], ids)
    rows = inside(page, page.by_id("members"), "li", cls="member-row")
    kinds = {text_of(inside(page, row, cls="member-name")[0]): text_of(inside(page, row, cls="member-kind")[0])
             for row in rows}
    assert kinds == {"Mia": "Person (you)", "Olivia": "Person", "Twin": "Group"}


@pytest.mark.parametrize("role", ["viewer", "runner", "editor"])
def test_a_member_below_owner_reads_the_members_and_changes_nothing(client, world, role):
    people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["mia"], role)
    page = finance_page(client, people["mia"], ids)
    dialog = page.by_id("members")
    rows = inside(page, dialog, "li", cls="member-row")
    assert texts(inside(page, dialog, cls="member-name")) == ["Mia", "Olivia"]
    badges = {text_of(inside(page, row, cls="member-name")[0]): texts(inside(page, row, cls="badge")) for row in rows}
    assert badges == {"Mia": [role.capitalize()], "Olivia": ["Owner"]}
    assert not [form for form in page.find("form") if "/members" in (form.attrs.get("action") or "")]
    assert not [d for d in page.find("dialog") if (d.attrs.get("id") or "").startswith("member-")]
    assert page.by_id("field-member") is None
    assert "Only an owner of the project changes its members." in text_of(page.by_id("members-text"))
    assert not page.find(data_dialog="edit") and not page.find(data_dialog="delete")
    assert page.by_id("edit") is None and page.by_id("delete") is None
    assert_members_dialogs_sound(page, f"finance as {role}")


@pytest.mark.parametrize("role", ["viewer", "runner", "editor"])
def test_a_change_of_the_members_below_owner_is_the_403_page(client, world, role):
    people, ids = world
    database = client.app.state.database
    members = members_of(database, ids["finance"])
    set_role(database, ids["finance"], people["mia"], role)
    sign_in(client, people["mia"])
    before = last_event(database)
    olivia = members["Olivia"][0]
    for path, data in ((f"/projects/{ids['finance']}/members", {"member": f"user-{people['otto'].id}", "role": "owner"}),
                       (f"/projects/{ids['finance']}/members/{olivia}", {"role": "viewer"}),
                       (f"/projects/{ids['finance']}/members/{olivia}/remove", {})):
        response = post(client, path, data)
        assert response.status_code == 403, path
        assert texts(Page(response.text).find("p", cls="error-text")) == [ROLE_SENTENCE], path
    assert project_events(database, before) == []
    assert members_of(database, ids["finance"])["Olivia"] == (olivia, "owner")
    assert "Otto" not in members_of(database, ids["finance"])


def test_who_does_not_see_the_project_gets_the_404_page(client, world):
    people, ids = world
    database = client.app.state.database
    olivia = members_of(database, ids["finance"])["Olivia"][0]
    sign_in(client, people["otto"])
    for path in (f"/projects/{ids['finance']}/members", f"/projects/{ids['finance']}/members/{olivia}",
                 f"/projects/{ids['finance']}/members/{olivia}/remove"):
        assert post(client, path, {"member": f"user-{people['otto'].id}", "role": "owner"}).status_code == 404, path
    with database.session() as db:
        legal = projects.create_team(db, people["admin"], name="Legal", color="#f07a7a", description="")
        foreign = db.scalar(select(ProjectMember.id).where(ProjectMember.project_id == legal.id))
    sign_in(client, people["mia"])
    for member_id in (999999, 0, 99999999999, foreign):
        for suffix in ("", "/remove"):
            path = f"/projects/{ids['finance']}/members/{member_id}{suffix}"
            assert post(client, path, {"role": "viewer"}).status_code == 404, path


# --- adding, changing, removing -------------------------------------------------------------------

def test_an_owner_adds_a_person_and_the_dialog_opens_again(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    here = f"/projects/{ids['finance']}?q=in"
    response = post(client, f"/projects/{ids['finance']}/members",
                    {"member": f"user-{people['otto'].id}", "role": "editor", "next": here})
    assert (response.status_code, response.headers["location"]) == \
        (303, f"/projects/{ids['finance']}?q=in&members=1&saved=project_member_added#members")
    assert members_of(database, ids["finance"])["Otto"][1] == "editor"
    assert [(e[0], e[1], e[2], e[3]) for e in project_events(database, before)] == \
        [("project.member_added", people["mia"].id, "project", str(ids["finance"]))]
    page = page_of(client, response.headers["location"].split("#")[0])
    assert "Member added to the project." in page.toasts()[0].text
    assert "3 members" in text_of(page.find("p", cls="subtitle")[0])
    sign_in(client, people["otto"])
    page = page_of(client, f"/projects/{ids['finance']}")  # Otto sees Finance now, and edits in it
    assert page.find("button", data_dialog="new")


def test_adding_a_group_gives_its_members_the_role_at_once(client, world):
    people, ids = world
    sign_in(client, people["otto"])
    page_of(client, f"/projects/{ids['finance']}", 404)
    sign_in(client, people["mia"])
    response = post(client, f"/projects/{ids['finance']}/members",
                    {"member": f"group-{ids['support']}", "role": "editor"})
    assert response.status_code == 303
    page = page_of(client, f"/projects/{ids['finance']}")
    rows = inside(page, page.by_id("members"), "li", cls="member-row")
    assert texts(inside(page, rows[-1], cls="member-name")) == ["Support"]
    assert texts(inside(page, rows[-1], cls="member-kind")) == ["Group"]
    sign_in(client, people["otto"])
    page = page_of(client, f"/projects/{ids['finance']}")
    assert page.find("button", data_dialog="new") and page.by_id("move-workflow") is None  # moving: an owner's
    assert page.by_id("edit") is None  # an editor through the group, no owner
    assert post(client, f"/workflows/{ids['Invoices']}", {"name": "Bills", "description": "", "tags": ""}) \
        .status_code == 303


def test_a_refused_addition_comes_back_in_the_open_dialog(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    before = last_event(database)
    for data, field, message in (({"member": "", "role": "editor"}, "field-member", "Choose a user or a group."),
                                 ({"member": "user-abc", "role": "editor"}, "field-member",
                                  "This user or group does not exist."),
                                 ({"member": "group-99999999999", "role": "editor"}, "field-member",
                                  "This user or group does not exist."),
                                 ({"member": f"user-{people['mia'].id}", "role": "editor"}, "field-member",
                                  "Already a member of the project."),
                                 ({"member": f"user-{people['otto'].id}", "role": "boss"}, "field-new-role",
                                  "Choose one of the roles.")):
        response = post(client, f"/projects/{ids['finance']}/members", data)
        assert response.status_code == 422, data
        page = Page(response.text)
        assert open_dialogs(page) == ["members"], data
        target = page.by_id(field)
        assert target.attrs.get("aria-invalid") == "true" and message in page.described_by(target), data
        assert message in text_of(page.find(cls="problems")[0]), data
        page.assert_in_page_links_land()
        assert inline_problems(response.text) == [], data
    typed = Page(post(client, f"/projects/{ids['finance']}/members",
                      {"member": f"user-{people['otto'].id}", "role": "boss"}).text)
    assert chosen(typed, typed.by_id("field-member")) == [f"user-{people['otto'].id}"]  # what was chosen stays
    typed = Page(post(client, f"/projects/{ids['finance']}/members", {"member": "", "role": "editor"}).text)
    assert chosen(typed, typed.by_id("field-new-role")) == ["editor"]
    assert project_events(database, before) == []


def test_an_owner_changes_a_role(client, world):
    people, ids = world
    database = client.app.state.database
    olivia = members_of(database, ids["finance"])["Olivia"][0]
    sign_in(client, people["mia"])
    before = last_event(database)
    response = post(client, f"/projects/{ids['finance']}/members/{olivia}", {"role": "editor"})
    assert (response.status_code, response.headers["location"]) == \
        (303, f"/projects/{ids['finance']}?members=1&saved=project_member_role_changed#members")
    assert members_of(database, ids["finance"])["Olivia"] == (olivia, "editor")
    assert [e[0] for e in project_events(database, before)] == ["project.member_role_changed"]
    assert "Role changed." in page_of(client, response.headers["location"].split("#")[0]).toasts()[0].text
    before = last_event(database)
    again = post(client, f"/projects/{ids['finance']}/members/{olivia}", {"role": "editor"})
    assert again.headers["location"] == f"/projects/{ids['finance']}?members=1&saved=nothing_changed#members"
    assert project_events(database, before) == []


def test_the_last_owner_is_offered_neither_another_role_nor_remove(client, world):
    """R6, as Settings → Users hides what R2 forbids: the project's only active owner shows the role
    as a badge with a note, without a choice of the role and without Remove."""
    people, ids = world
    database = client.app.state.database
    members = members_of(database, ids["finance"])
    set_role(database, ids["finance"], people["owner"], "editor")
    mia, olivia = members["Mia"][0], members["Olivia"][0]
    page = finance_page(client, people["mia"], ids)
    dialog = page.by_id("members")
    rows = {text_of(inside(page, row, cls="member-name")[0]): row for row in inside(page, dialog, cls="member-row")}
    assert page.by_id(f"field-role-{mia}") is None and page.by_id(f"member-{mia}-remove") is None
    assert not page.find(data_dialog=f"member-{mia}-remove")
    assert texts(inside(page, rows["Mia"], cls="badge")) == ["Owner"]
    assert texts(inside(page, rows["Mia"], cls="member-note")) == ["The last owner"]
    assert page.by_id(f"field-role-{olivia}") is not None and page.by_id(f"member-{olivia}-remove") is not None
    assert_members_dialogs_sound(page, "the last owner")
    set_role(database, ids["finance"], people["owner"], "owner")  # two owners again: both may change
    page = finance_page(client, people["mia"], ids)
    assert page.by_id(f"field-role-{mia}") is not None and not page.find(cls="member-note")


def test_the_last_owner_keeps_the_role_with_the_problem_in_the_summary(client, world):
    """Sent anyway, the change or removal is refused; the row has no field for the problem, so the
    summary at the top says it, with the dialog closed (forms.opened_dialog)."""
    people, ids = world
    database = client.app.state.database
    members = members_of(database, ids["finance"])
    set_role(database, ids["finance"], people["owner"], "editor")
    mia = members["Mia"][0]
    sign_in(client, people["mia"])
    before = last_event(database)
    for path, data in ((f"/projects/{ids['finance']}/members/{mia}", {"role": "viewer"}),
                       (f"/projects/{ids['finance']}/members/{mia}/remove", {})):
        response = post(client, path, data)
        assert response.status_code == 422, path
        page = Page(response.text)
        assert open_dialogs(page) == [], path
        assert LAST_OWNER in text_of(page.find(cls="problems")[0]), path
        assert not page.find(cls="field-error"), path
        page.assert_in_page_links_land()
    assert members_of(database, ids["finance"])["Mia"] == (mia, "owner")
    assert project_events(database, before) == []


def test_a_disabled_member_shows_only_to_the_owners_and_admins_of_the_instance(client, world):
    """R16, as the directory: Mia, Finance's owner and no admin, does not see Otto, a disabled owner
    of it, so the note "The last owner" on her row (Olivia is an editor now) tells nothing she
    does not see, and the head counts what she sees. The admin sees Otto marked disabled, with the
    choice of the role and Remove, and the note on Mia's row as well."""
    people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["owner"], "editor")
    set_role(database, ids["finance"], people["otto"], "owner")
    with database.session() as db:
        db.get(User, people["otto"].id).disabled = True
    otto = members_of(database, ids["finance"])["Otto"][0]

    def head(page: Page) -> list[str]:
        return texts(inside(page, page.find("p", cls="subtitle")[0], "button", data_dialog="members"))

    page = finance_page(client, people["mia"], ids)
    dialog = page.by_id("members")
    assert texts(inside(page, dialog, cls="member-name")) == ["Mia", "Olivia"] and head(page) == ["2 members"]
    assert texts(inside(page, dialog, cls="member-note")) == ["The last owner"]
    assert "Disabled" not in text_of(dialog) and page.by_id(f"member-{otto}-remove") is None
    sign_in(client, people["admin"])
    page = page_of(client, f"/projects/{ids['finance']}")
    dialog = page.by_id("members")
    rows = {text_of(inside(page, row, cls="member-name")[0]): row for row in inside(page, dialog, cls="member-row")}
    assert list(rows) == ["Mia", "Olivia", "Otto"] and head(page) == ["3 members"]
    assert {name: texts(inside(page, inside(page, row, cls="member-who")[0], cls="badge"))
            for name, row in rows.items()} == {"Mia": [], "Olivia": [], "Otto": ["Disabled"]}
    assert texts(inside(page, rows["Mia"], cls="member-note")) == ["The last owner"]
    assert page.by_id(f"field-role-{otto}") is not None and page.by_id(f"member-{otto}-remove") is not None
    assert_members_dialogs_sound(page, "a disabled member")


def test_a_disabled_account_answers_as_an_unknown_id_to_an_owner_who_is_no_admin(client, world):
    """R16 on the page: Mia, Finance's owner and no admin, sends Otto (a disabled editor of Finance)
    or Nell (a disabled account in no project) anyway and gets the very page an unknown id gets:
    the problem at the choice when adding, the 404 page for a change or removal, never a name.
    The admin still adds, changes and removes them."""
    people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        db.get(User, people["otto"].id).disabled = True
        nell = User(email="nell@example.com", name="Nell", instance_role="member", disabled=True)
        db.add(nell)
        db.flush()
        nell = nell.id
    otto = members_of(database, ids["finance"])["Otto"][0]
    finance, last = f"/projects/{ids['finance']}/members", last_event(database)
    sign_in(client, people["mia"])

    def answer(path: str, data: dict, named: str) -> tuple[int, str]:
        response = post(client, path, data)
        assert "Otto" not in response.text and "Nell" not in response.text, (path, data)
        return response.status_code, response.text.replace(named, "NAMED")

    for role in ("viewer", "boss"):
        unknown = answer(finance, {"member": "user-999999", "role": role}, "user-999999")
        assert unknown[0] == 422 and "This user or group does not exist." in unknown[1]
        for user_id in (people["otto"].id, nell):
            assert answer(finance, {"member": f"user-{user_id}", "role": role}, f"user-{user_id}") == unknown
    for suffix, data in (("", {"role": "viewer"}), ("", {"role": "boss"}), ("/remove", {})):
        unknown = answer(f"{finance}/999999{suffix}", data, f"{finance}/999999")
        assert unknown[0] == 404
        assert answer(f"{finance}/{otto}{suffix}", data, f"{finance}/{otto}") == unknown, suffix
    assert project_events(database, last) == []
    sign_in(client, people["admin"])
    for path, data in ((finance, {"member": f"user-{nell}", "role": "viewer"}), (f"{finance}/{otto}", {"role": "runner"}),
                       (f"{finance}/{otto}/remove", {})):
        assert post(client, path, data).status_code == 303, path
    assert [event[0] for event in project_events(database, last)] == [
        "project.member_added", "project.member_role_changed", "project.member_removed"]


def test_an_owner_removes_a_member_after_a_question(client, world):
    people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], "viewer")
    otto = members_of(database, ids["finance"])["Otto"][0]
    page = finance_page(client, people["mia"], ids)
    remove = page.by_id(f"member-{otto}-remove")
    assert "They no longer see the project, unless one of their groups is a member." in text_of(remove)
    before = last_event(database)
    response = post(client, f"/projects/{ids['finance']}/members/{otto}/remove", {"next": f"/projects/{ids['finance']}"})
    assert (response.status_code, response.headers["location"]) == \
        (303, f"/projects/{ids['finance']}?members=1&saved=project_member_removed#members")
    assert "Otto" not in members_of(database, ids["finance"])
    assert [e[0] for e in project_events(database, before)] == ["project.member_removed"]
    assert "Member removed from the project." in page_of(client, response.headers["location"].split("#")[0]) \
        .toasts()[0].text


def test_an_owner_who_leaves_the_project_goes_to_the_projects(client, world):
    people, ids = world
    database = client.app.state.database
    mia = members_of(database, ids["finance"])["Mia"][0]
    sign_in(client, people["mia"])
    response = post(client, f"/projects/{ids['finance']}/members/{mia}/remove")
    assert (response.status_code, response.headers["location"]) == (303, "/projects?saved=project_left")
    page = page_of(client, response.headers["location"])
    assert "You're no longer a member of the project." in page.toasts()[0].text
    page_of(client, f"/projects/{ids['finance']}", 404)


# --- a personal project ---------------------------------------------------------------------------

def test_a_personal_project_shows_its_owner_and_takes_no_members(client, world):
    people, ids = world
    for person in ("mia", "owner"):  # its owner, and an admin who looks
        sign_in(client, people[person])
        page = page_of(client, f"/projects/{ids['mia']}")
        subtitle = page.find("p", cls="subtitle")[0]
        assert texts(inside(page, subtitle, "button", data_dialog="members")) == ["1 member"], person
        dialog = page.by_id("members")
        assert texts(inside(page, dialog, cls="member-name")) == ["Mia"], person
        assert texts(inside(page, dialog, cls="badge")) == ["Owner"], person
        assert "A personal project has only its owner." in text_of(page.by_id("members-text")), person
        assert page.by_id("field-member") is None and not inside(page, dialog, "form", method="post"), person
        assert_members_dialogs_sound(page, person)
    database = client.app.state.database
    before = last_event(database)
    response = post(client, f"/projects/{ids['mia']}/members", {"member": f"user-{people['otto'].id}",
                                                                "role": "viewer"})
    assert response.status_code == 422
    assert "A personal project cannot have other members." in text_of(Page(response.text).find(cls="problems")[0])
    assert project_events(database, before) == []


def test_a_personal_project_of_a_deleted_account_says_so(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        db.get(Project, ids["mia"]).owner_user_id = None
    sign_in(client, people["owner"])
    page = page_of(client, f"/projects/{ids['mia']}")
    assert texts(inside(page, page.find("p", cls="subtitle")[0], "button", data_dialog="members")) == ["0 members"]
    assert "Its owner's account was deleted." in text_of(page.by_id("members"))


# --- the forms, the languages ---------------------------------------------------------------------

@pytest.mark.parametrize("suffix", ["", "/{member}", "/{member}/remove"])
def test_a_change_of_the_members_without_its_csrf_token_is_refused(client, world, suffix):
    people, ids = world
    database = client.app.state.database
    member = members_of(database, ids["finance"])["Olivia"][0]
    sign_in(client, people["mia"])
    before = last_event(database)
    path = f"/projects/{ids['finance']}/members" + suffix.format(member=member)
    response = client.post(path, data={"csrf_token": "forged", "member": f"user-{people['otto'].id}",
                                       "role": "viewer"})
    assert response.status_code == 403
    assert events_after(database, before) == []
    client.cookies.clear()
    response = client.post(path, data={"member": f"user-{people['otto'].id}", "role": "viewer"})
    assert (response.status_code, response.headers.get("location", "")[:6]) == (303, "/login")


@pytest.mark.parametrize("code", ["project_member_added", "project_member_role_changed", "project_member_removed",
                                  "project_left"])
def test_every_change_of_the_members_has_its_toast_in_both_languages(client, world, code):
    from flowyard.web import forms

    people, _ids = world
    sign_in(client, people["mia"])
    for language in ("en", "cs"):
        client.put("/api/v1/me/language", json={"language": language}, headers={"X-Flowyard": "1"})
        toasts = Page(client.get(f"/projects?saved={code}").text).toasts()
        assert len(toasts) == 1 and i18n.translate(forms.SAVED_MESSAGES[code], language) in toasts[0].text
    assert i18n.translate(forms.SAVED_MESSAGES[code], "cs") != forms.SAVED_MESSAGES[code]


def test_the_dialog_in_czech(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    client.put("/api/v1/me/language", json={"language": "cs"}, headers={"X-Flowyard": "1"})
    assert "Přidat člověka nebo skupinu…" in client.get(f"/projects/{ids['finance']}").text
    response = client.get(f"/projects/{ids['finance']}?members=1")
    assert inline_problems(response.text) == []
    page = Page(response.text)
    assert texts(page.find("button", data_dialog="members")) == ["2 členové", "Oprávnění"]
    assert text_of(page.by_id("members-title")) == "Oprávnění projektu „Finance“"
    choice = page.by_id(f"field-role-{members_of(client.app.state.database, ids['finance'])['Mia'][0]}")
    assert [text for _value, text in options(page, choice)] == ["Čtenář", "Operátor", "Editor", "Vlastník"]
    assert [e.attrs.get("label") for e in inside(page, page.by_id("field-member"), "optgroup")] == ["Lidé", "Skupiny"]


def test_a_hostile_translation_is_escaped_in_the_dialog(client, world, monkeypatch):
    from tests.test_translation_attack import ESCAPED, RAW, attack_translation

    people, ids = world
    sign_in(client, people["mia"])
    client.put("/api/v1/me/language", json={"language": "cs"}, headers={"X-Flowyard": "1"})
    refused = {"member": "", "role": "boss"}
    monkeypatch.setitem(i18n.TRANSLATIONS, "cs", attack_translation())
    for response in (client.get(f"/projects/{ids['finance']}"), client.get(f"/projects/{ids['mia']}"),
                     post(client, f"/projects/{ids['finance']}/members", refused),
                     client.get("/projects?saved=project_left")):
        assert RAW not in response.text and ESCAPED in response.text


# --- an admin of the instance who is no owner of the project (P1-P3) ----------------------

MANAGED_AS_ADMIN = "You manage this project as an admin."
OWNERLESS = "Nobody owns this project. Add an owner in Permissions."


def test_an_admin_manages_a_project_as_an_admin(client, world):
    people, ids = world
    page = finance_page(client, people["admin"], ids)
    assert MANAGED_AS_ADMIN in text_of(page.by_id("members"))
    for person in ("owner", "mia"):  # members with the role owner
        assert MANAGED_AS_ADMIN not in text_of(finance_page(client, people[person], ids).by_id("members")), person


def test_a_project_without_an_owner_says_so_to_who_may_add_one(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        db.execute(delete(ProjectMember).where(ProjectMember.project_id == ids["finance"],
                                               ProjectMember.role == "owner"))
        db.add(ProjectMember(project_id=ids["finance"], user_id=people["otto"].id, role="viewer"))
    for person in ("admin", "owner"):
        page = finance_page(client, people[person], ids)
        assert OWNERLESS in text_of(page.find("main")[0]), person
    assert OWNERLESS not in text_of(finance_page(client, people["otto"], ids).find("main")[0])


def test_an_admin_who_owns_through_a_group_is_no_admin_here(client, world):
    """Review M9: an owner of the project through a group manages it as its owner, as Mine says."""
    people, ids = world
    with client.app.state.database.session() as db:
        db.add(GroupMember(group_id=ids["support"], user_id=people["admin"].id))
        db.add(ProjectMember(project_id=ids["finance"], group_id=ids["support"], role="owner"))
    assert MANAGED_AS_ADMIN not in text_of(finance_page(client, people["admin"], ids).by_id("members"))


def test_the_plain_page_links_to_the_choice_of_new_members(client, world):
    """Left in TODO.md: with a large directory every page of a project carried every account and
    group as a choice; the choice is drawn on the dialog's own address only (?members=1)."""
    people, ids = world
    sign_in(client, people["owner"])
    page = page_of(client, f"/projects/{ids['finance']}?q=in")
    assert page.by_id("field-member") is None
    link = [a for a in page.find("a") if "data-choices" in a.attrs]
    assert [a.attrs["href"] for a in link] == [f"/projects/{ids['finance']}?q=in&members=1#members"]
