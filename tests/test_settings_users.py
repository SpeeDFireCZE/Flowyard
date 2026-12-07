# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Users (design of users and API keys, section 5, R1-R3 and R14): the tabs of Settings,
the list of accounts and what an admin of the instance does to them through dialogs.

- An action the actor may not take (R1: an admin leaves the owners alone and makes nobody an owner;
  nobody disables, deletes or sets the password of themselves; R2: the last active local owner
  with a password keeps the role; S11: only a local account with a password becomes an owner) is
  not shown, and the server refuses it when it is posted anyway.
- Disable and Delete name the team projects left without an owner (P2) before they are done.
- Every form comes back to the section with a toast (?saved=), "Nothing changed." for a save that
  changes nothing; a refused form comes back with its dialog open and the problem at its field.

The people are those of tests/_world.py with passwords (Olivia owns the instance, Adam is an
admin, Mia and Otto are members), Dee, a member from a directory (LDAP, no password), and the team
project Marketing, whose only owner is Mia (Finance has Olivia and Mia)."""
from __future__ import annotations

import html
import re

import pytest
from sqlalchemy import select, update

from flowyard import accounts, i18n, instance_settings, projects, users_admin, web_sessions
from flowyard.models import ProjectMember, User, UserSession
from flowyard.web import forms
from tests._world import add_user, build, events_after, last_event, sign_in
from tests.conftest import sign_in_cookie
from tests.test_dialogs import typed_into
from tests.test_forms import Page

PASSWORD = "a-good-password-1"
HASH = accounts.hash_password(PASSWORD)
ACCOUNT_FORBIDDEN = "You can't change this account."
LAST_ADMIN = "The instance must keep at least one active local admin with a password."
ROLE_UNKNOWN = "Choose one of the roles."
SECTIONS = ("interface", "users", "groups", "sign-in", "email", "notifications", "api", "secret-stores", "runs", "tasks", "database", "log", "updates",
            "trash")


# --- the world and the helpers the settings tests share ------------------------------------------

def build_settings_world(database) -> tuple[dict[str, User], dict[str, int]]:
    people, ids = build(database)
    with database.session() as db:
        for key in ("owner", "admin", "mia", "otto"):
            db.get(User, people[key].id).password_hash = HASH
        dee = add_user(db, "Dee", "member")
        dee.auth_source = "ldap"
        people["dee"] = dee
        marketing = projects.create_team(db, db.get(User, people["admin"].id), name="Marketing", color="#5fd0ae",
                                         description="")
        db.execute(update(ProjectMember).where(ProjectMember.project_id == marketing.id,
                                               ProjectMember.user_id == people["admin"].id)
                   .values(user_id=people["mia"].id))
        ids["marketing"] = marketing.id
    return people, ids


@pytest.fixture
def world(client):
    return build_settings_world(client.app.state.database)


def page_of(client, path: str, status: int = 200) -> Page:
    response = client.get(path)
    assert response.status_code == status, (path, response.status_code)
    return Page(response.text)


def text_of(element) -> str:
    return " ".join(element.text.split())


def token_of(client, path: str = "/settings") -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert match, path
    return match.group(1)


def post(client, path: str, data: dict | None = None, *, page: str = "/settings"):
    return client.post(path, data={"csrf_token": token_of(client, page), **(data or {})})


def redirected(response, location: str) -> bool:
    return response.status_code == 303 and response.headers["location"] == location


def dialog_ids(page: Page) -> set[str]:
    return {dialog.attrs.get("id") for dialog in page.find("dialog")}


def open_dialogs(page: Page) -> list[str]:
    return [dialog.attrs.get("id") for dialog in page.find("dialog") if "is-open" in dialog.classes()]


def assert_dialogs_sound(page: Page, where: str) -> set[str]:
    """The rules of tests/test_dialogs.py for every dialog of `page`: labelled by its heading, its
    cross in a form of method dialog, one foot whose last action is its only submit, Cancel a link
    to #content, closedby="closerequest" exactly when one types into it, and every button that opens
    it of type button. Returns the ids of the dialogs one types into."""
    typed = set()
    for dialog in page.find("dialog"):
        key = dialog.attrs.get("id")
        heading = page.by_id(dialog.attrs.get("aria-labelledby") or "")
        assert heading is not None and heading.tag == "h2" and heading.inside("dialog") is dialog, (where, key)
        crosses = [b for b in page.find("button", cls="dialog-close") if b.inside("dialog") is dialog]
        assert len(crosses) == 1 and crosses[0].inside("form").attrs.get("method") == "dialog", (where, key)
        feet = [e for e in page.find(cls="dialog-foot") if e.inside("dialog") is dialog]
        assert len(feet) == 1, (where, key)
        actions = [e for e in page.elements if e.tag in ("a", "button") and feet[0] in e.parents
                   and e.inside("noscript") is None]
        submits = [e for e in actions if e.tag == "button" and e.attrs.get("type") == "submit"]
        assert actions and (not submits or (actions[-1] is submits[-1] and len(submits) == 1)), (where, key)
        cancel = [e for e in page.find("a", href="#content") if e.inside("dialog") is dialog]
        assert len(cancel) == 1 and "data-dialog-close" in cancel[0].attrs, (where, key)
        if typed_into(page, dialog):
            typed.add(key)
            assert dialog.attrs.get("closedby") == "closerequest", (where, key)
        elif key == "run-result":  # a double click on Run must not close it (review of plan 28b)
            assert dialog.attrs.get("closedby") == "closerequest", (where, key)
        else:
            assert dialog.attrs.get("closedby") == "any", (where, key)
    for trigger in [e for e in page.elements if "data-dialog" in e.attrs]:
        target = page.by_id(trigger.attrs["data-dialog"])
        assert target is not None and target.tag == "dialog", (where, trigger.attrs["data-dialog"])
        assert trigger.tag == "button" and trigger.attrs.get("type") == "button", where
        assert trigger.attrs.get("aria-haspopup") == "dialog", where
        # Without JavaScript a link to the dialog stands in for the button (noscript.css shows it).
        key = trigger.attrs["data-dialog"]  # Runs: without JavaScript the list of the page, #runs (plan 28c)
        links = [link for link in page.find("a", href="#runs" if key == "runs-window" else f"#{key}")
                 if link.inside("noscript") is not None]
        assert links and "reveal" in target.classes(), (where, trigger.attrs["data-dialog"])
    for button in page.find("button"):
        form = button.inside("form")
        if "danger" in button.classes() or (form is not None and (form.attrs.get("action") or "").endswith(
                ("/delete", "/revoke"))):
            assert button.inside("dialog") is not None, (where, text_of(button))
    page.assert_in_page_links_land()
    return typed


def sessions_of(database, user_id: int) -> int:
    with database.session() as db:
        return len(list(db.scalars(select(UserSession.id).where(UserSession.user_id == user_id))))


def give_sessions(client, user: User, count: int = 2) -> None:
    from datetime import timedelta

    with client.app.state.database.session() as db:
        for _ in range(count):
            web_sessions.create_session(db, db.get(User, user.id), max_age=timedelta(hours=1), ip=None,
                                        user_agent=None)


def stored(database, user_id: int) -> User | None:
    with database.session() as db:
        return db.get(User, user_id)


def actions_after(database, last: int) -> list[str]:
    return [action for action, *_rest in events_after(database, last)]


def users_address(chosen: User | None = None) -> str:
    """Settings → Users; with `chosen`, the address that draws that account's dialogs."""
    return "/settings?section=users" + (f"&user={chosen.id}" if chosen is not None else "")


def users_page(client, person: User, chosen: User | None = None) -> Page:
    """Settings → Users as `person` sees it, with the dialogs of `chosen` (none: of nobody)."""
    sign_in(client, person)
    return page_of(client, users_address(chosen))


def row_of(page: Page, user: User):
    return page.by_id(f"user-{user.id}")


def row_actions(page: Page, user: User):
    """The actions of the row of `user` (row_menu_light: app.js makes its menu of them), or None."""
    found = page.find(data_menu_from=f"user-{user.id}")
    assert len(found) <= 1
    return found[0] if found else None


def actions_of(page: Page, user: User) -> set[str]:
    """What the row of `user` offers: the items of its menu, each a link to the address that draws
    the account's dialog ("role", "password", "disable", "delete", "api-keys"), and its form
    "enable"."""
    actions, found = row_actions(page, user), set()
    prefix = f"{users_address(user)}#user-{user.id}-"
    for item in page.find("a") if actions is not None else ():
        if actions in item.parents:
            assert item.attrs.get("href", "").startswith(prefix), item.attrs
            found.add(item.attrs["href"][len(prefix):])
    if page.by_id(f"user-{user.id}-enable") is not None:
        found.add("enable")
    return found


def dialogs_of(page: Page, user: User) -> set[str]:
    """The dialogs of `user` the page draws, by action."""
    prefix = f"user-{user.id}-"
    return {key[len(prefix):] for key in dialog_ids(page) if key and key.startswith(prefix)}


# --- the tabs ---------------------------------------------------------------------------------------

def test_settings_have_the_tabs_interface_users_groups_api_log_and_updates(client, world):
    people, _ids = world
    sign_in(client, people["admin"])
    for key in SECTIONS:
        page = page_of(client, f"/settings?section={key}")
        tabs = page.find("nav", cls="tabs")[0]
        links = [e for e in page.find("a") if tabs in e.parents]
        assert [link.attrs.get("href") for link in links] == [f"/settings?section={s}" for s in SECTIONS], key
        assert [text_of(link) for link in links] == ["Interface", "Users", "Groups", "Sign-in", "Email", "Notifications", "API", "Secret stores", "Runs", "Tasks and backups",
                                                      "Database", "Log", "Updates", "Trash"]
        assert [link.attrs.get("href") for link in links if link.attrs.get("aria-current") == "page"] == \
            [f"/settings?section={key}"]
        options = [e for e in page.find("option") if any("tabs-select" in up.classes() for up in e.parents)]
        assert [o.attrs.get("value") for o in options] == list(SECTIONS)
        assert [o.attrs.get("value") for o in options if "selected" in o.attrs] == [key]
    assert "Default language" in text_of(page_of(client, "/settings?section=nonsense").find("main")[0])


def test_only_the_owners_and_admins_open_the_sections(client, world):
    people, _ids = world
    for person in ("mia", "dee"):
        sign_in(client, people[person])
        for key in SECTIONS:
            assert client.get(f"/settings?section={key}").status_code == 403, (person, key)
    sign_in(client, people["owner"])
    for key in SECTIONS:
        assert client.get(f"/settings?section={key}").status_code == 200, key


def test_the_sections_are_in_czech_too(client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    with client.app.state.database.session() as db:
        db.get(User, people["owner"].id).language = "cs"
    page = page_of(client, "/settings?section=users")
    tabs = page.find("nav", cls="tabs")[0]
    assert [text_of(e) for e in page.find("a") if tabs in e.parents] == \
        [i18n.translate(word, "cs") for word in ("Interface", "Users", "Groups", "Sign-in#a tab", "Email#a tab", "Notifications", "API", "Secret stores", "Runs", "Tasks and backups",
                                                 "Database", "Log", "Updates", "Trash")]
    assert i18n.translate("Users", "cs") != "Users"


# --- the list ----------------------------------------------------------------------------------------

def test_the_list_shows_every_account_with_its_role_source_state_and_last_sign_in(client, world):
    people, _ids = world
    from datetime import UTC, datetime

    with client.app.state.database.session() as db:
        db.get(User, people["otto"].id).disabled = True
        db.get(User, people["mia"].id).last_login_at = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
    page = users_page(client, people["owner"])
    assert [text_of(e) for e in page.find(cls="user-name")] == ["Adam", "Dee", "Mia", "Olivia", "Otto"]
    assert len(page.find("tr", cls="user-row")) == 5
    mia, otto, dee, olivia = (text_of(row_of(page, people[key])) for key in ("mia", "otto", "dee", "owner"))
    assert people["mia"].email in mia and "Member" in mia and "Local account" in mia and "Active" in mia
    assert "2026-01-05" in mia
    assert "Disabled" in otto and "never" in otto
    assert "Directory (LDAP)" in dee
    assert "Admin" in olivia and "(you)" in olivia and "(you)" not in mia
    assert "5 accounts" in text_of(page.find("section", id="users")[0])


def test_an_admin_has_every_action_on_the_others_but_not_on_herself(client, world):
    people, _ids = world
    page = users_page(client, people["owner"])
    assert actions_of(page, people["mia"]) == {"role", "password", "disable", "delete", "api-keys"}
    assert actions_of(page, people["admin"]) == {"role", "password", "disable", "delete", "api-keys"}
    # A directory account has no password here; its exception for API keys is shown, but locked.
    assert actions_of(page, people["dee"]) == {"role", "disable", "delete", "api-keys"}
    # Her own row: the role (Adam keeps the instance too) and her exception; one's own password
    # changes in My account.
    assert actions_of(page, people["owner"]) == {"role", "api-keys"}
    assert "add-user" in dialog_ids(page)


def test_the_roles_offered_are_admin_and_member(client, world):
    """W1: every account, from a directory too, may be an admin or a member."""
    people, _ids = world

    def roles_offered(person, checked=False):
        page = users_page(client, people["owner"], people[person])
        dialog = page.by_id(f"user-{people[person].id}-role")
        return [e.attrs.get("value") for e in page.find("input", type="radio", name="role")
                if e.inside("dialog") is dialog and (not checked or "checked" in e.attrs)]

    assert roles_offered("mia") == ["admin", "member"]
    assert roles_offered("dee") == ["admin", "member"]
    assert roles_offered("admin", checked=True) == ["admin"]


def test_an_admin_has_every_action_on_another_admin(client, world):
    """W1: the admins are equal."""
    people, _ids = world
    page = users_page(client, people["admin"], people["owner"])
    assert actions_of(page, people["owner"]) == {"role", "password", "disable", "delete", "api-keys"}
    dialog = page.by_id(f"user-{people['owner'].id}-role")
    assert [e.attrs.get("value") for e in page.find("input", type="radio", name="role")
            if e.inside("dialog") is dialog] == ["admin", "member"]
    add = page.by_id("add-user")
    assert [e.attrs.get("value") for e in page.find("input", type="radio", name="role")
            if e.inside("dialog") is add] == ["admin", "member"]
    # Adam's own row: his role (Olivia keeps the instance too) and his exception, nothing else.
    assert actions_of(page, people["admin"]) == {"role", "api-keys"}


def test_the_actions_the_page_hides_are_refused_by_the_server(client, world):
    people, _ids = world
    database = client.app.state.database
    adam, mia = people["admin"], people["mia"]
    sign_in(client, adam)
    last = last_event(database)
    for path, data in ((f"/settings/users/{adam.id}/disable", {}), (f"/settings/users/{adam.id}/delete", {}),
                       (f"/settings/users/{adam.id}/password", {"password": "another-password-1"})):
        response = post(client, path, data)
        assert response.status_code == 403, path
        assert ACCOUNT_FORBIDDEN in html.unescape(response.text), path
    for path, data in ((f"/settings/users/{mia.id}/role", {"role": "owner"}),
                       ("/settings/users", {"name": "Boss", "email": "boss@example.com", "role": "owner",
                                            "password": "another-password-1"})):
        response = post(client, path, data)
        assert response.status_code == 422 and ROLE_UNKNOWN in html.unescape(response.text), path
    assert actions_after(database, last) == []
    assert stored(database, mia.id).instance_role == "member"


def test_a_member_changes_no_account(client, world):
    people, _ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    token = token_of(client, "/account")
    last = last_event(database)
    for path in ("/settings/users", f"/settings/users/{people['otto'].id}/role",
                 f"/settings/users/{people['otto'].id}/disable", f"/settings/users/{people['otto'].id}/delete",
                 f"/settings/users/{people['otto'].id}/password", f"/settings/users/{people['otto'].id}/api-keys"):
        response = client.post(path, data={"csrf_token": token, "role": "admin", "name": "X", "email": "x@example.com",
                                           "password": "another-password-1", "api_keys_override": "allow"})
        assert response.status_code == 403, path
    assert actions_after(database, last) == []


def test_the_last_local_admin_keeps_the_role_when_she_posts_it_anyway(client, world):
    """Her row offers no role, so the refusal has no dialog to open: the summary at the top says it."""
    people, _ids = world
    olivia = people["owner"]
    with client.app.state.database.session() as db:
        db.get(User, people["admin"].id).password_hash = None  # Adam no longer keeps the instance
    sign_in(client, olivia)
    response = post(client, f"/settings/users/{olivia.id}/role", {"role": "member"})
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == []
    assert LAST_ADMIN in text_of(page.find(cls="problems")[0])
    page.assert_in_page_links_land()
    for path in (f"/settings/users/{olivia.id}/disable", f"/settings/users/{olivia.id}/delete"):
        assert post(client, path).status_code == 403  # oneself
    assert stored(client.app.state.database, olivia.id).instance_role == "admin"


def test_the_dialogs_of_the_users_follow_the_rules_of_dialogs(client, world):
    people, _ids = world
    for person in ("owner", "admin"):
        page = users_page(client, people[person], people["mia"])
        typed = assert_dialogs_sound(page, person)
        assert "add-user" in typed and f"user-{people['mia'].id}-password" in typed
        assert f"user-{people['mia'].id}-delete" not in typed and f"user-{people['mia'].id}-role" not in typed


def test_the_page_draws_the_dialogs_of_the_account_its_address_names(client, world):
    """I1: the dialogs of one account, the one ?user= names (each item of a row's menu links there,
    also without JavaScript); the list alone draws only Add user."""
    people, _ids = world
    page = users_page(client, people["owner"])
    assert dialog_ids(page) == {"add-user"}
    mia = people["mia"]
    # Each action once: the row's links and buttons, which app.js makes the menu (no copy in <noscript>).
    actions = row_actions(page, mia)
    assert actions.attrs.get("role") == "group" and actions.attrs.get("aria-label") == "Actions for Mia"
    assert actions.inside("noscript") is None and not page.find("noscript", cls="row-actions")
    assert [e for e in page.find("a") if actions in e.parents and "data-danger" in e.attrs] == \
        [e for e in page.find("a") if actions in e.parents and e.attrs["href"].endswith(("-disable", "-delete"))]
    # The icon of every menu ⋯, once.
    assert client.get(users_address()).text.count('<template id="menu-icon"><svg class="icon"') == 1
    chosen = page_of(client, users_address(mia))
    assert dialogs_of(chosen, mia) == actions_of(chosen, mia) == {"role", "password", "disable", "delete", "api-keys"}
    assert dialog_ids(chosen) == {"add-user"} | {f"user-{mia.id}-{action}" for action in dialogs_of(chosen, mia)}
    assert all("reveal" in chosen.by_id(f"user-{mia.id}-{action}").classes() for action in dialogs_of(chosen, mia))
    for value in ("999999", "nonsense", "-1", "9" * 5000, ""):
        assert dialog_ids(page_of(client, f"/settings?section=users&user={value}")) == {"add-user"}, value
    # Another admin's account gets its dialogs like anybody's (W1).
    assert f"user-{people['owner'].id}-disable" in dialog_ids(users_page(client, people["admin"], people["owner"]))


def test_a_hundred_accounts_keep_the_page_small(client, world, monkeypatch):
    """I1: no dialog per account, and the projects left without an owner are looked up only for the
    account named."""
    people, _ids = world
    with client.app.state.database.session() as db:
        for number in range(100):
            add_user(db, f"Member {number:03d}", "member")
    looked_up = []
    lookup = users_admin.projects_left_without_owner
    monkeypatch.setattr(users_admin, "projects_left_without_owner",
                        lambda *args: looked_up.append(args[2]) or lookup(*args))
    sign_in(client, people["owner"])
    listing = client.get("/settings?section=users")
    assert listing.status_code == 200 and len(Page(listing.text).find("tr", cls="user-row")) == 105
    # a dialog per account would add some 100 kB; the tabs of plans 30 and 31 added a few hundred bytes once
    assert len(listing.text.encode()) < 155_000, len(listing.text.encode())
    assert looked_up == []
    chosen = client.get(users_address(people["mia"]))
    # the side panel's tooltips and both icons of its button (review of plans 51-54, M12) added some 1.7 kB once
    assert len(chosen.text.encode()) < 165_000 and looked_up == [people["mia"].id]


# --- add a user -----------------------------------------------------------------------------------

def test_an_admin_adds_a_user_with_a_first_password(client, world):
    people, _ids = world
    database = client.app.state.database
    sign_in(client, people["admin"])
    page = page_of(client, "/settings?section=users")
    add = page.by_id("add-user")
    hint = [e for e in page.find("p", cls="hint") if e.inside("dialog") is add]
    assert any("Give it to the user; they can change it in My account." in text_of(e) for e in hint)
    last = last_event(database)
    response = post(client, "/settings/users", {"name": " Nora ", "email": "Nora@Example.com", "role": "admin",
                                                "password": "nora-password-1"})
    assert redirected(response, "/settings?section=users&saved=user_created")
    with database.session() as db:
        nora = db.scalar(select(User).where(User.email == "nora@example.com"))
        assert (nora.name, nora.instance_role, nora.auth_source) == ("Nora", "admin", "local")
        assert accounts.verify_password("nora-password-1", nora.password_hash)
    assert actions_after(database, last) == ["user.created", "project.created"]
    assert "User added." in text_of(page_of(client, "/settings?section=users&saved=user_created").toasts()[0])


def test_a_refused_new_user_comes_back_in_its_dialog_with_what_was_typed(client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    response = post(client, "/settings/users", {"name": "Nora", "email": people["mia"].email.upper(),
                                                "role": "admin", "password": "short"})
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == ["add-user"]
    assert page.by_id("field-name").attrs.get("value") == "Nora"
    email = page.by_id("field-email")
    assert email.attrs.get("value") == people["mia"].email.upper() and email.attrs.get("aria-invalid") == "true"
    assert "A user with this email address exists already." in page.described_by(email)
    password = page.by_id("field-password")
    assert "value" not in password.attrs and password.attrs.get("aria-invalid") == "true"
    add = page.by_id("add-user")
    assert [e.attrs.get("value") for e in page.find("input", type="radio", name="role")
            if e.inside("dialog") is add and "checked" in e.attrs] == ["admin"]
    page.assert_in_page_links_land()


# --- the role -------------------------------------------------------------------------------------

def test_a_new_role_ends_the_sessions_and_the_same_role_changes_nothing(client, world):
    people, _ids = world
    database = client.app.state.database
    mia = people["mia"]
    give_sessions(client, mia)
    sign_in(client, people["owner"])
    dialog = page_of(client, users_address(mia)).by_id(f"user-{mia.id}-role")
    assert "Their sessions end, so they sign in again with the new role." in text_of(dialog)
    last = last_event(database)
    assert redirected(post(client, f"/settings/users/{mia.id}/role", {"role": "admin"}),
                      "/settings?section=users&saved=user_role_changed")
    assert stored(database, mia.id).instance_role == "admin" and sessions_of(database, mia.id) == 0
    assert actions_after(database, last) == ["user.role_changed"]
    assert redirected(post(client, f"/settings/users/{mia.id}/role", {"role": "admin"}),
                      "/settings?section=users&saved=nothing_changed")
    assert actions_after(database, last) == ["user.role_changed"]


def test_one_who_changes_their_own_role_is_signed_out(client, world):
    people, _ids = world
    database = client.app.state.database
    adam = people["admin"]
    sign_in(client, adam)
    dialog = page_of(client, users_address(adam)).by_id(f"user-{adam.id}-role")
    assert "You'll be signed out and sign in again with the new role." in text_of(dialog)
    response = post(client, f"/settings/users/{adam.id}/role", {"role": "member"})
    assert redirected(response, "/login?saved=own_role_changed")
    assert stored(database, adam.id).instance_role == "member" and sessions_of(database, adam.id) == 0
    assert client.get("/settings").status_code == 303  # signed out
    login_page = page_of(client, "/login?saved=own_role_changed")
    assert "Your role changed. Sign in again." in text_of(login_page.toasts()[0])


def test_the_role_owner_is_refused_at_its_field(client, world):
    people, _ids = world
    dee = people["dee"]
    sign_in(client, people["owner"])
    response = post(client, f"/settings/users/{dee.id}/role", {"role": "owner"})
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == [f"user-{dee.id}-role"]
    assert ROLE_UNKNOWN in page.described_by(page.radio_group(f"role-{dee.id}"))


# --- the password ---------------------------------------------------------------------------------

def test_an_admin_sets_a_password_and_the_sessions_end(client, world):
    people, _ids = world
    database = client.app.state.database
    otto = people["otto"]
    give_sessions(client, otto)
    sign_in(client, people["admin"])
    page = page_of(client, users_address(otto))
    dialog = page.by_id(f"user-{otto.id}-password")
    assert "Their sessions end, so they sign in again with the new password." in text_of(dialog)
    assert [e for e in page.find("input", type="password") if e.inside("dialog") is dialog][0].attrs.get("id") == \
        f"field-password-{otto.id}"
    response = post(client, f"/settings/users/{otto.id}/password", {"password": "otto-new-password"})
    assert redirected(response, "/settings?section=users&saved=user_password_set")
    assert accounts.verify_password("otto-new-password", stored(database, otto.id).password_hash)
    assert sessions_of(database, otto.id) == 0


def test_a_short_password_comes_back_at_its_field_in_its_dialog(client, world):
    people, _ids = world
    otto = people["otto"]
    sign_in(client, people["admin"])
    response = post(client, f"/settings/users/{otto.id}/password", {"password": "short"})
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == [f"user-{otto.id}-password"]
    field = page.by_id(f"field-password-{otto.id}")
    assert field.attrs.get("aria-invalid") == "true" and "value" not in field.attrs
    assert i18n.translate_with("Password must have at least {min} characters.", "en",
                               min=accounts.MIN_PASSWORD_LENGTH) in page.described_by(field)
    page.assert_in_page_links_land()


def test_a_directory_account_gets_no_password_here(client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    response = post(client, f"/settings/users/{people['dee'].id}/password", {"password": "dee-password-1"})
    assert response.status_code == 422
    assert "This account signs in through its directory and has no password here." in response.text


# --- disable, enable, delete (P2) -------------------------------------------------------------------

def test_disable_and_delete_name_the_projects_left_without_an_owner(client, world):
    people, _ids = world
    mia, otto = users_page(client, people["admin"], people["mia"]), page_of(client, users_address(people["otto"]))
    left = "Their team projects that nobody else owns will have no owner: Marketing. Add one in each project's Permissions."
    for action in ("disable", "delete"):
        assert left in text_of(mia.by_id(f"user-{people['mia'].id}-{action}")), action
        assert "will have no owner" not in text_of(otto.by_id(f"user-{people['otto'].id}-{action}")), action
    assert "Their personal project and its workflows stay, without an owner." in \
        text_of(otto.by_id(f"user-{people['otto'].id}-delete"))


def test_disabling_the_last_owner_of_a_project_leaves_it_without_one(client, world):
    people, ids = world
    database = client.app.state.database
    mia, adam = people["mia"], people["admin"]
    give_sessions(client, mia)
    sign_in(client, adam)
    response = post(client, f"/settings/users/{mia.id}/disable")
    assert redirected(response, "/settings?section=users&saved=user_disabled_left")
    assert stored(database, mia.id).disabled and sessions_of(database, mia.id) == 0
    with database.session() as db:
        assert db.scalar(select(ProjectMember.role).where(ProjectMember.project_id == ids["marketing"],
                                                          ProjectMember.user_id == adam.id)) is None
    page = page_of(client, "/settings?section=users&saved=user_disabled_left")
    assert "have no owner now" in text_of(page.toasts()[0])
    assert actions_of(page, mia) == {"role", "password", "enable", "delete", "api-keys"}
    assert redirected(post(client, f"/settings/users/{mia.id}/disable"),
                      "/settings?section=users&saved=nothing_changed")
    assert redirected(post(client, f"/settings/users/{mia.id}/enable"), "/settings?section=users&saved=user_enabled")
    assert not stored(database, mia.id).disabled
    assert redirected(post(client, f"/settings/users/{mia.id}/enable"),
                      "/settings?section=users&saved=nothing_changed")
    assert redirected(post(client, f"/settings/users/{people['otto'].id}/disable"),
                      "/settings?section=users&saved=user_disabled")


def test_deleting_a_user_leaves_their_projects_without_an_owner_and_keeps_the_personal_one(client, world):
    people, ids = world
    database = client.app.state.database
    mia, olivia = people["mia"], people["owner"]
    sign_in(client, olivia)
    response = post(client, f"/settings/users/{mia.id}/delete")
    assert redirected(response, "/settings?section=users&saved=user_deleted_left")
    assert stored(database, mia.id) is None
    with database.session() as db:
        assert db.scalar(select(ProjectMember.role).where(ProjectMember.project_id == ids["marketing"],
                                                          ProjectMember.user_id == olivia.id)) is None
    assert redirected(post(client, f"/settings/users/{people['otto'].id}/delete"),
                      "/settings?section=users&saved=user_deleted")
    assert post(client, f"/settings/users/{people['otto'].id}/delete").status_code == 404


def test_the_last_local_admin_cannot_be_taken_away_by_another_admin(client, world):
    """With a second local admin, Olivia's row offers Disable and Delete to him; once Olivia is the
    only one left with a password, the server refuses them and the page says why."""
    people, _ids = world
    database = client.app.state.database
    adam = people["admin"]
    page = users_page(client, adam)
    assert {"disable", "delete", "role"} <= actions_of(page, people["owner"])
    with database.session() as db:
        db.get(User, adam.id).password_hash = None  # Adam no longer keeps the instance
    response = post(client, f"/settings/users/{people['owner'].id}/disable")
    assert response.status_code == 422 and LAST_ADMIN in text_of(Page(response.text).find(cls="problems")[0])
    assert not stored(database, people["owner"].id).disabled


# --- the exception for API keys of their own ----------------------------------------------------------

def test_the_exception_for_api_keys_is_chosen_as_cards_and_saved(client, world):
    people, _ids = world
    database = client.app.state.database
    otto = people["otto"]
    sign_in(client, people["admin"])
    page = page_of(client, users_address(otto))
    group = page.radio_group(f"api_keys_override-{otto.id}")
    radios = [e for e in page.find("input", type="radio", name="api_keys_override") if group in e.parents]
    assert [(e.attrs.get("value"), "checked" in e.attrs) for e in radios] == \
        [("groups", True), ("allow", False), ("deny", False)]
    assert redirected(post(client, f"/settings/users/{otto.id}/api-keys", {"api_keys_override": "allow"}),
                      "/settings?section=users&saved=user_api_keys_saved")
    assert stored(database, otto.id).api_keys_override == "allow"
    assert redirected(post(client, f"/settings/users/{otto.id}/api-keys", {"api_keys_override": "allow"}),
                      "/settings?section=users&saved=nothing_changed")
    assert redirected(post(client, f"/settings/users/{otto.id}/api-keys", {"api_keys_override": "groups"}),
                      "/settings?section=users&saved=user_api_keys_saved")
    assert stored(database, otto.id).api_keys_override is None
    response = post(client, f"/settings/users/{otto.id}/api-keys", {"api_keys_override": "always"})
    assert response.status_code == 422
    assert open_dialogs(Page(response.text)) == [f"user-{otto.id}-api-keys"]


def test_a_directory_account_shows_its_exception_locked(client, world):
    people, _ids = world
    database = client.app.state.database
    dee = people["dee"]
    sign_in(client, people["owner"])
    page = page_of(client, users_address(dee))
    dialog = page.by_id(f"user-{dee.id}-api-keys")
    radios = [e for e in page.find("input", type="radio", name="api_keys_override") if e.inside("dialog") is dialog]
    assert radios and all("disabled" in e.attrs for e in radios)
    assert "Accounts from a directory can't have API keys of their own yet." in text_of(dialog)
    assert not [f for f in page.find("form", method="post") if f.inside("dialog") is dialog]
    response = post(client, f"/settings/users/{dee.id}/api-keys", {"api_keys_override": "allow"})
    assert response.status_code == 403
    assert stored(database, dee.id).api_keys_override is None


# --- no inline code -------------------------------------------------------------------------------

@pytest.mark.parametrize("language", ["en", "cs"])
def test_no_section_has_inline_code(client, world, language):
    from tests.test_no_inline_js import inline_problems

    people, _ids = world
    with client.app.state.database.session() as db:
        db.get(User, people["owner"].id).language = language
    sign_in(client, people["owner"])
    for key in SECTIONS:
        response = client.get(f"/settings?section={key}")
        assert response.status_code == 200 and inline_problems(response.text) == [], key


# --- the toasts -------------------------------------------------------------------------------------

def _new_codes() -> list[str]:
    return [code for code in forms.SAVED_MESSAGES if code.startswith(("user_", "group_", "api_", "own_"))]


TOAST_PAGES = {"user_": "/settings?section=users", "group_": "/settings?section=groups", "api_": "/settings?section=api",
               "own_key_": "/account", "own_role_": "/login"}


@pytest.mark.parametrize("code", _new_codes())
def test_every_save_of_the_sections_has_its_toast_in_both_languages(client, owner, code):
    path = next(page for prefix, page in TOAST_PAGES.items() if code.startswith(prefix))
    for language in ("en", "cs"):
        with client.app.state.database.session() as db:
            db.get(User, owner[0].id).language = language
            instance_settings.set(db, instance_settings.DEFAULT_LANGUAGE_KEY, language)
        if path != "/login":
            sign_in_cookie(client, owner[0].id)
        toasts = page_of(client, f"{path}{'&' if '?' in path else '?'}saved={code}").toasts()
        assert len(toasts) == 1, (code, language)
        assert i18n.translate(forms.SAVED_MESSAGES[code], language) in toasts[0].text, (code, language)
    assert i18n.translate(forms.SAVED_MESSAGES[code], "cs") != forms.SAVED_MESSAGES[code]


def test_the_theme_switch_comes_back_to_the_tab_of_a_refused_form(client):
    """Left from the look review: after a refused form on a tab the switch went to the first tab."""
    people, _ids = build_settings_world(client.app.state.database)
    sign_in(client, people["admin"])
    refused = post(client, "/settings/users", {"name": "", "email": "nobody", "role": "member", "password": "x"},
                   page="/settings?section=users")
    assert refused.status_code == 422
    assert 'name="next" value="/settings?section=users"' in refused.text
