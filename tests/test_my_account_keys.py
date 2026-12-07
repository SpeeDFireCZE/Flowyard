# SPDX-License-Identifier: AGPL-3.0-or-later
"""My account → API keys (design of users and API keys, section 5, R7, R8 and R13), and the
server's memory that shows a new key once (web/secrets.py).

The card lists one's own keys (name, preview, created, last used) with New key (a dialog with the
name) and Revoke (a dialog). A new key is shown once, with Copy and "Save it now, you won't see it
again.", and never again: not after a reload, not in the address, the audit or the log. The card
is there only for an account that may have keys of its own; one that lost the right but still has
keys sees them, can revoke them and learns why they don't work; an account from a directory
learns that it can't have them yet.

The people are those of tests/test_settings_users.py: Olivia (an owner) may always have keys; Otto
(a member) only by a group or his exception; Dee comes from LDAP."""
from __future__ import annotations

import html
import logging
import re

import pytest
from sqlalchemy import select

from flowyard import api_keys, instance_settings
from flowyard.models import ApiKey, AuditEvent, Group, GroupMember, User
from flowyard.web import secrets as held
from tests._world import last_event, sign_in
from tests.test_forms import Page
from tests.test_settings_users import (PASSWORD, actions_after, assert_dialogs_sound, build_settings_world, open_dialogs,
                                       page_of, post, redirected, text_of)

SHOWN_ONCE = "Save it now, you won't see it again."


@pytest.fixture
def world(client):
    return build_settings_world(client.app.state.database)


def account(client, person) -> Page:
    sign_in(client, person)
    return page_of(client, "/account")


def own_keys(database, user_id: int) -> list[str]:
    with database.session() as db:
        return list(db.scalars(select(ApiKey.name).where(ApiKey.user_id == user_id).order_by(ApiKey.id)))


def create(client, name: str):
    return post(client, "/account/api-keys", {"key_name": name, "key_password": PASSWORD}, page="/account")


# --- who sees the card -------------------------------------------------------------------------------

def test_an_owner_has_the_card_with_new_key(client, world):
    people, _ids = world
    page = account(client, people["owner"])
    card = page.by_id("api-keys")
    assert card is not None and card.tag == "section"
    assert "You have no API key yet." in text_of(card)
    assert page.by_id("new-key") is not None
    assert [b for b in page.find("button") if b.attrs.get("data-dialog") == "new-key"]
    assert assert_dialogs_sound(page, "account") == {"new-key"}


def test_a_member_has_the_card_only_with_the_right(client, world):
    people, _ids = world
    database = client.app.state.database
    otto = people["otto"]
    assert account(client, otto).by_id("api-keys") is None
    with database.session() as db:
        group = Group(name="Scripts", name_key="scripts", description="", may_have_api_keys=True)
        db.add(group)
        db.flush()
        db.add(GroupMember(group_id=group.id, user_id=otto.id))
    assert account(client, otto).by_id("new-key") is not None
    with database.session() as db:
        db.get(User, otto.id).api_keys_override = "deny"
    assert account(client, otto).by_id("api-keys") is None
    assert create(client, "Sneaky").status_code == 403
    assert own_keys(database, otto.id) == []


def test_a_member_who_lost_the_right_still_sees_and_revokes_their_keys(client, world):
    people, _ids = world
    database = client.app.state.database
    otto = people["otto"]
    with database.session() as db:
        user = db.get(User, otto.id)
        user.api_keys_override = "allow"
        key, _token = api_keys.create_personal(db, user, name="Old sync")
        user.api_keys_override = "deny"
        key_id = key.id
    page = account(client, otto)
    card = page.by_id("api-keys")
    assert "Old sync" in text_of(card) and page.by_id("new-key") is None
    assert "Your account may not use keys of its own now, so these don't work." in text_of(card)
    assert page.by_id(f"own-key-{key_id}-revoke") is not None
    assert redirected(post(client, f"/account/api-keys/{key_id}/revoke", page="/account"),
                      "/account?saved=own_key_revoked")
    assert own_keys(database, otto.id) == []


def test_an_account_from_a_directory_learns_why_it_has_no_keys(client, world):
    people, _ids = world
    page = account(client, people["dee"])
    card = page.by_id("api-keys")
    assert card is not None and "Accounts from a directory can't have API keys of their own yet." in text_of(card)
    assert page.by_id("new-key") is None


# --- a new key is shown once (Review Focus 5) ----------------------------------------------------------

def test_a_new_key_is_shown_once_with_copy_and_never_again(client, world, caplog):
    people, _ids = world
    database = client.app.state.database
    caplog.set_level(logging.DEBUG)
    olivia = people["owner"]
    sign_in(client, olivia)
    last = last_event(database)
    response = create(client, "  Laptop  ")
    assert response.status_code == 303
    location = response.headers["location"]
    assert re.fullmatch(r"/account\?key=[A-Za-z0-9_-]+", location), location
    first = client.get(location)
    assert first.headers["cache-control"] == "no-store"
    page = Page(first.text)
    token = page.by_id("new-key-value").attrs.get("value")
    assert token.startswith(api_keys.PREFIX) and len(token) == 46 and token not in location
    card = page.by_id("new-key-card")
    assert SHOWN_ONCE in text_of(card) and "Laptop" in text_of(card) and card.inside("section", id="api-keys")
    assert [b for b in page.find("button") if b.attrs.get("data-copy") == "new-key-value"]
    with database.session() as db:
        key = db.scalar(select(ApiKey).where(ApiKey.user_id == olivia.id))
        assert (key.name, key.token_hash) == ("Laptop", api_keys.fingerprint(token))
        details = [repr(e.details) for e in db.scalars(select(AuditEvent).where(AuditEvent.id > last))]
    assert actions_after(database, last) == ["api_key.created"] and not [d for d in details if token[3:] in d]
    again = client.get(location)
    assert token[3:] not in again.text and Page(again.text).by_id("new-key-value") is None
    assert "The new key can't be shown again." in html.unescape(again.text)
    listed = text_of(Page(again.text).by_id("api-keys"))
    assert "Laptop" in listed and f"{api_keys.PREFIX}{token[3:9]}…" in listed and "never" in listed
    assert client.get("/api/v1/me/api-keys").json()["items"][0]["name"] == "Laptop"
    assert token[3:] not in caplog.text


def test_the_key_of_the_settings_is_not_shown_on_my_account(client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    location = post(client, "/settings/api/keys", {"key_name": "Service", "mode": "all"}).headers["location"]
    handle = location.rsplit("=", 1)[1]
    assert Page(client.get(f"/account?key={handle}").text).by_id("new-key-value") is None
    assert Page(client.get(location).text).by_id("new-key-value") is not None


def test_a_refused_name_comes_back_in_the_dialog(client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    response = create(client, "x" * 61)
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == ["new-key"]
    field = page.by_id("field-key_name")
    assert field.attrs.get("value") == "x" * 61 and field.attrs.get("aria-invalid") == "true"
    assert "The name can have at most 60 characters." in page.described_by(field)
    page.assert_in_page_links_land()


def test_the_limit_is_said_at_the_top_and_the_dialog_stays_closed(client, world):
    people, _ids = world
    database = client.app.state.database
    with database.session() as db:
        instance_settings.set(db, instance_settings.API_OWN_KEY_LIMIT_KEY, "1")
    sign_in(client, people["owner"])
    assert create(client, "One").status_code == 303
    page = account(client, people["owner"])
    assert "You may have 1 active key of your own." in text_of(page.by_id("api-keys"))
    response = create(client, "Two")
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == []
    assert "limit: 1" in text_of(page.find(cls="problems")[0])
    assert own_keys(database, people["owner"].id) == ["One"]


def test_revoking_an_own_key_asks_first_and_only_ones_own(client, world):
    people, _ids = world
    database = client.app.state.database
    with database.session() as db:
        mine, _token = api_keys.create_personal(db, db.get(User, people["owner"].id), name="Mine")
        theirs, _token = api_keys.create_personal(db, db.get(User, people["admin"].id), name="Adam's")
        mine_id, theirs_id = mine.id, theirs.id
    page = account(client, people["owner"])
    dialog = page.by_id(f"own-key-{mine_id}-revoke")
    assert "Revoke the key “Mine”?" in text_of(dialog) and "Whatever uses it stops working at once." in text_of(dialog)
    # Each row's button names its key, for who lists the buttons of the page; so does its link without JavaScript.
    openers = page.find(data_dialog=f"own-key-{mine_id}-revoke") + page.find("a", href=f"#own-key-{mine_id}-revoke")
    assert [e.attrs.get("aria-label") for e in openers] == ["Revoke the key Mine…"] * 2
    assert post(client, f"/account/api-keys/{theirs_id}/revoke", page="/account").status_code == 404
    assert redirected(post(client, f"/account/api-keys/{mine_id}/revoke", page="/account"),
                      "/account?saved=own_key_revoked")
    assert own_keys(database, people["owner"].id) == [] and own_keys(database, people["admin"].id) == ["Adam's"]
    assert "Key revoked." in text_of(page_of(client, "/account?saved=own_key_revoked").toasts()[0])


# --- the server's memory -----------------------------------------------------------------------------

def test_a_held_secret_is_taken_once_by_its_owner_at_its_place():
    handle = held.hold_secret("fy_value", owner_id=7, place="account")
    assert held.take_secret(handle, owner_id=8, place="account") is None
    assert held.take_secret(handle, owner_id=7, place="settings") is None
    assert held.take_secret(handle, owner_id=7, place="account") == "fy_value"
    assert held.take_secret(handle, owner_id=7, place="account") is None
    for nonsense in (None, "", 42, "no-such-handle"):
        assert held.take_secret(nonsense, owner_id=7, place="account") is None


def test_a_held_secret_expires_after_ten_minutes(monkeypatch):
    assert held.LIFETIME == 600
    start = held.now()
    handle = held.hold_secret("fy_value", owner_id=7, place="account")
    monkeypatch.setattr(held, "now", lambda: start + held.LIFETIME - 1)
    later = held.hold_secret("fy_later", owner_id=7, place="account")
    assert held.take_secret(handle, owner_id=7, place="account") == "fy_value"
    monkeypatch.setattr(held, "now", lambda: start + 2 * held.LIFETIME)
    assert held.take_secret(later, owner_id=7, place="account") is None


def test_the_memory_keeps_at_most_its_ceiling(monkeypatch):
    monkeypatch.setattr(held, "HELD_MAX", 3)
    handles = [held.hold_secret(f"fy_{number}", owner_id=1, place="account") for number in range(5)]
    assert held.take_secret(handles[0], owner_id=1, place="account") is None  # the oldest went first
    assert held.take_secret(handles[4], owner_id=1, place="account") == "fy_4"


def test_app_js_copies_the_key_and_forgets_it_when_the_page_goes():
    """Copy puts the key on the clipboard (navigator.clipboard; without it the field is selected for
    copying by hand); the address forgets ?key=, and the key leaves the page when it is left, so the
    way back (the browser's cache of pages) does not show it again. Without JavaScript the field
    stays selectable and the button is hidden (noscript.css). The menus of rows live in app.js now,
    for every page."""
    from tests.test_dialogs import APP_CODE, NOSCRIPT_CSS

    for hook in ("data-copy", "navigator.clipboard", "writeText", ".select()", "data-copied", 'delete("key")',
                 "pagehide", "data-secret", "data-menu-button", "aria-expanded", '"ArrowDown"', '"Escape"'):
        assert hook in APP_CODE, hook
    assert re.search(r"\[data-copy\][^{]*\{[^}]*display:\s*none", re.sub(r"/\*.*?\*/", "", NOSCRIPT_CSS, flags=re.DOTALL))
