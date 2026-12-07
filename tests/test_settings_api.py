# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → API (design of users and API keys, section 5, R7-R10, R12, R13; adapted in its shape
from Jellyscope's Settings → API, same author): the cards Keys (every key, service and personal,
with its kind and rights, and Usage, Rights, Disable or Enable, Revoke), Keys of their own (the
limit), Usage (the log, by key and page, and how long it is kept) and How to use the API.

A new service key is shown once (Review Focus 5): the form redirects with ?key=<handle of the
server's memory>, the page takes the key from there once, and it is never in the address, the
audit, the log or the log of API requests. Keys only read: the dialog offers everything (read) or
some of the read areas.

The people are those of tests/test_settings_users.py. Keys: Grafana (service, everything, by
Olivia), Backup (service, workflows and runs, by Adam), Olivia's own key, Mia's own key (she is
allowed) and Otto's own key, which stopped working when his exception became "deny" (R13)."""
from __future__ import annotations

import html
import logging
import re
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from flowyard import api_keys, i18n, instance_settings
from flowyard.models import API_SCOPES, ApiKey, ApiRequest, AuditEvent, User
from tests._world import last_event, sign_in
from tests.test_forms import Page
from tests.test_settings_users import (PASSWORD, actions_after, assert_dialogs_sound, build_settings_world, open_dialogs,
                                       page_of, post, redirected, text_of)

SHOWN_ONCE = "Save it now, you won't see it again."


def build_api_world(client):
    """The people of tests/test_settings_users.py and the keys above (people, ids)."""
    database = client.app.state.database
    people, ids = build_settings_world(database)
    with database.session() as db:
        olivia, adam = db.get(User, people["owner"].id), db.get(User, people["admin"].id)
        mia, otto = db.get(User, people["mia"].id), db.get(User, people["otto"].id)
        mia.api_keys_override = otto.api_keys_override = "allow"
        db.flush()
        keys = {"grafana": api_keys.create_service(db, olivia, name="Grafana", scopes=["*"]),
                "backup": api_keys.create_service(db, adam, name="Backup",
                                                  scopes=["workflows:read", "executions:read"]),
                "olivia": api_keys.create_personal(db, olivia, name="Olivia's laptop"),
                "mia": api_keys.create_personal(db, mia, name="Mia's script"),
                "otto": api_keys.create_personal(db, otto, name="Otto's sync")}
        otto.api_keys_override = "deny"
        for name, (key, token) in keys.items():
            ids[f"key-{name}"] = key.id
            ids[f"token-{name}"] = token
    return people, ids


@pytest.fixture
def world(client):
    return build_api_world(client)


def api_page(client, person, query: str = "") -> Page:
    sign_in(client, person)
    return page_of(client, f"/settings?section=api{query}")


def stored_key(database, key_id: int) -> ApiKey | None:
    with database.session() as db:
        return db.get(ApiKey, key_id)


def handle_of(response) -> str:
    assert response.status_code == 303
    match = re.fullmatch(r"/settings\?section=api&key=([A-Za-z0-9_-]+)", response.headers["location"])
    assert match, response.headers["location"]
    return match.group(1)


def newest_token(database) -> tuple[int, str]:
    """(id, preview) of the newest key: the tests find the whole key only on the page."""
    with database.session() as db:
        key = db.scalar(select(ApiKey).order_by(ApiKey.id.desc()).limit(1))
        return key.id, api_keys.PREFIX + key.preview


def shown_key(page: Page) -> str | None:
    field = page.by_id("new-key-value")
    return None if field is None else field.attrs.get("value")


# --- the keys -------------------------------------------------------------------------------------

def test_the_keys_card_shows_every_key_with_its_kind_rights_and_state(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        db.get(ApiKey, ids["key-backup"]).disabled_at = datetime(2026, 11, 1, tzinfo=UTC)
    page = api_page(client, people["owner"])
    rows = page.find("tr", cls="key-row")
    assert [row.attrs.get("id") for row in rows] == [f"key-{ids['key-' + name]}"
                                                     for name in ("otto", "mia", "olivia", "backup", "grafana")]
    grafana, backup = text_of(page.by_id(f"key-{ids['key-grafana']}")), text_of(page.by_id(f"key-{ids['key-backup']}"))
    mia, otto = text_of(page.by_id(f"key-{ids['key-mia']}")), text_of(page.by_id(f"key-{ids['key-otto']}"))
    assert "Grafana" in grafana and "Service: everything" in grafana and "Active" in grafana and "never" in grafana
    assert "Service: workflows, runs" in backup and "Disabled" in backup
    assert "Own: Mia" in mia and "Active" in mia
    assert "Own: Otto" in otto and "Not allowed" in otto  # R13: it stays in the list
    preview = api_keys.PREFIX + ids["token-grafana"][3:9]
    assert f"{preview}…" in grafana
    body = client.get("/settings?section=api").text
    for name in ("grafana", "backup", "olivia", "mia", "otto"):
        assert ids[f"token-{name}"][3:] not in body, name


def key_address(key_id: int | None = None) -> str:
    """Settings → API; with `key_id`, the address that draws that key's dialogs (Rights, Revoke)."""
    return "/settings?section=api" + (f"&key_id={key_id}" if key_id is not None else "")


def key_actions(page: Page, key_id: int) -> list[str]:
    """The items of the key's menu (row_menu_light: app.js makes the menu of them): the address of
    each link, "form <id>" for each button of a form."""
    found = page.find(data_menu_from=f"key-{key_id}")
    assert len(found) == 1, key_id
    return [e.attrs["href"] if e.tag == "a" else f"form {e.attrs['form']}" for e in page.elements
            if found[0] in e.parents and e.tag in ("a", "button")]


def dialogs_of_key(page: Page, key_id: int) -> set[str]:
    prefix = f"key-{key_id}-"
    return {d.attrs["id"][len(prefix):] for d in page.find("dialog") if d.attrs.get("id", "").startswith(prefix)}


def test_each_key_has_usage_rights_disable_or_enable_and_revoke(client, world):
    """The items of a key's menu link to the address that draws its dialogs (as Settings → Users does)."""
    people, ids = world
    page = api_page(client, people["owner"])
    grafana, mia = ids["key-grafana"], ids["key-mia"]
    assert key_actions(page, grafana) == [f"/settings?section=log&log_kind=api&log_key={grafana}#api-log",
                                          f"{key_address(grafana)}#key-{grafana}-rights", f"form key-{grafana}-disable",
                                          f"{key_address(grafana)}#key-{grafana}-revoke"]
    # A key of one's own: its Rights are its owner's, in My account (K7).
    assert key_actions(page, mia) == [f"/settings?section=log&log_kind=api&log_key={mia}#api-log", f"form key-{mia}-disable",
                                      f"{key_address(mia)}#key-{mia}-revoke"]
    assert page.by_id(f"key-{grafana}-disable").tag == "form"
    assert {d.attrs.get("id") for d in page.find("dialog")} == {"new-key"}
    assert dialogs_of_key(page_of(client, key_address(grafana)), grafana) == {"rights", "revoke"}
    assert dialogs_of_key(page_of(client, key_address(mia)), mia) == {"revoke"}
    # The Rights dialog has the filter of its projects and workflows to type into (K5).
    assert typed_dialogs(page_of(client, key_address(grafana))) == {"new-key", f"key-{grafana}-rights"}


def typed_dialogs(page: Page) -> set[str]:
    return assert_dialogs_sound(page, "api")


def test_a_hundred_keys_keep_the_page_small(client, world):
    """As Settings → Users (I1): no dialog per key, each action once in the page."""
    people, ids = world
    with client.app.state.database.session() as db:
        instance_settings.set_api_own_key_limit(db, 0, actor=db.get(User, people["owner"].id), ip=None)  # no limit
    with client.app.state.database.session() as db:
        olivia = db.get(User, people["owner"].id)
        for number in range(100):
            api_keys.create_personal(db, olivia, name=f"Script {number:03d}")
    sign_in(client, people["owner"])
    listing = client.get("/settings?section=api")
    assert len(Page(listing.text).find("tr", cls="key-row")) == 105
    assert len(listing.text.encode()) < 200_000, len(listing.text.encode())
    assert dialogs_of_key(Page(listing.text), ids["key-grafana"]) == set()


def test_an_admin_changes_the_keys_of_another_admin(client, world):
    """W1: the admins are equal, so Adam's page offers every action on Olivia's key."""
    people, ids = world
    olivia_key = ids["key-olivia"]
    page = api_page(client, people["admin"], f"&key_id={olivia_key}")
    assert page.by_id(f"key-{olivia_key}-revoke") is not None and page.by_id(f"key-{olivia_key}-disable") is not None
    assert redirected(post(client, f"/settings/api/keys/{olivia_key}/disable"),
                      "/settings?section=api&saved=api_key_disabled")
    assert stored_key(client.app.state.database, olivia_key).disabled_at is not None


# --- a new service key is shown once (Review Focus 5) ----------------------------------------------

def test_a_new_service_key_is_shown_once_and_never_again(client, world, caplog):
    people, _ids = world
    database = client.app.state.database
    caplog.set_level(logging.DEBUG)
    sign_in(client, people["owner"])
    last = last_event(database)
    response = post(client, "/settings/api/keys", {"key_name": "Grafana 2", "mode": "all"})
    handle = handle_of(response)
    key_id, preview = newest_token(database)
    assert stored_key(database, key_id).scopes == ["*"] and stored_key(database, key_id).kind == "service"
    first = client.get(response.headers["location"])
    assert first.headers["cache-control"] == "no-store"
    page = Page(first.text)
    token = shown_key(page)
    assert token and token.startswith(preview) and len(token) == 46
    card = page.by_id("new-key-card")
    assert SHOWN_ONCE in text_of(card) and "Grafana 2" in text_of(card)
    # app.js puts the focus on the card's heading, which a screen reader reads with the warning.
    title = page.by_id("new-key-card-title")
    assert title.inside("section") is card and title.attrs.get("tabindex") == "-1"
    assert SHOWN_ONCE in page.described_by(title)
    copy = [b for b in page.find("button") if b.attrs.get("data-copy") == "new-key-value"]
    assert len(copy) == 1 and copy[0].attrs.get("type") == "button" and text_of(copy[0]) == "Copy"
    assert "data-secret" in card.attrs
    # The second load, the way back, a reload: the key is gone from the server's memory.
    again = client.get(response.headers["location"])
    assert token not in again.text and shown_key(Page(again.text)) is None
    assert "The new key can't be shown again." in html.unescape(again.text)
    # Never in the address, the audit, the log or the log of API requests.
    assert token not in response.headers["location"] and token[3:] not in handle and handle not in token
    with database.session() as db:
        details = [repr(event.details) for event in db.scalars(select(AuditEvent).where(AuditEvent.id > last))]
    assert actions_after(database, last) == ["api_key.created"] and not [d for d in details if token[3:] in d]
    assert client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    with database.session() as db:
        logged = [repr((r.key_name, r.path, r.method, r.client_ip)) for r in db.scalars(select(ApiRequest))]
    assert logged and not [row for row in logged if token[3:] in row]
    assert token[3:] not in caplog.text


def test_the_new_key_is_shown_only_to_who_made_it(client, make_client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    location = post(client, "/settings/api/keys", {"key_name": "For Olivia", "mode": "all"}).headers["location"]
    other = make_client()
    sign_in(other, people["admin"])
    assert shown_key(Page(other.get(location).text)) is None
    assert shown_key(Page(client.get(location).text)) is not None  # Adam's look did not take it away


def test_the_handle_lives_for_ten_minutes(client, world, monkeypatch):
    from flowyard.web import secrets as held

    people, _ids = world
    sign_in(client, people["owner"])
    location = post(client, "/settings/api/keys", {"key_name": "Late", "mode": "all"}).headers["location"]
    now = held.now()
    monkeypatch.setattr(held, "now", lambda: now + held.LIFETIME + 1)
    assert shown_key(Page(client.get(location).text)) is None


def test_the_dialog_offers_everything_or_some_read_areas(client, world):
    people, _ids = world
    page = api_page(client, people["admin"])
    dialog = page.by_id("new-key")
    assert dialog.attrs.get("closedby") == "closerequest"
    modes = [e for e in page.find("input", type="radio", name="mode") if e.inside("dialog") is dialog]
    assert [(e.attrs.get("value"), "checked" in e.attrs) for e in modes] == [("all", True), ("selected", False)]
    scopes = [e for e in page.find("input", type="checkbox", name="scopes") if e.inside("dialog") is dialog]
    assert [e.attrs.get("value") for e in scopes] == list(API_SCOPES)
    words = text_of(dialog)
    assert "Everything (read)" in words and "Only selected" in words
    assert "Available once runs exist." in words and "The numbers of insights of the workflows" in words
    assert "Keys only read" in words and "never see personal projects" in words


def test_an_only_selected_key_keeps_its_areas_and_needs_one(client, world):
    people, _ids = world
    database = client.app.state.database
    sign_in(client, people["admin"])
    response = post(client, "/settings/api/keys", {"key_name": "Numbers", "mode": "selected",
                                                   "scopes": ["insights:read", "workflows:read"]})
    handle_of(response)
    key_id, _preview = newest_token(database)
    assert stored_key(database, key_id).scopes == ["workflows:read", "insights:read"]
    response = post(client, "/settings/api/keys", {"key_name": "  ", "mode": "selected"})
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == ["new-key"]
    assert "Choose at least one area." in page.described_by(page.by_id("field-scopes"))
    assert page.by_id("field-key_name").attrs.get("aria-invalid") == "true"
    modes = [e for e in page.find("input", type="radio", name="mode") if "checked" in e.attrs
             and e.inside("dialog") is page.by_id("new-key")]
    assert [e.attrs.get("value") for e in modes] == ["selected"]
    response = post(client, "/settings/api/keys", {"key_name": "Typed", "mode": "selected",
                                                   "scopes": ["users:read", "workflows:write"]})
    page = Page(response.text)
    assert response.status_code == 422 and page.by_id("field-key_name").attrs.get("value") == "Typed"
    checked = [e.attrs.get("value") for e in page.find("input", type="checkbox", name="scopes") if "checked" in e.attrs
               and e.inside("dialog") is page.by_id("new-key")]
    assert checked == ["users:read"]
    page.assert_in_page_links_land()


def test_the_rights_of_a_service_key_change_in_their_dialog(client, world):
    people, ids = world
    database = client.app.state.database
    backup = ids["key-backup"]
    page = api_page(client, people["owner"], f"&key_id={backup}")
    dialog = page.by_id(f"key-{backup}-rights")
    assert [e.attrs.get("value") for e in page.find("input", type="radio", name="mode")
            if e.inside("dialog") is dialog and "checked" in e.attrs] == ["selected"]
    assert [e.attrs.get("value") for e in page.find("input", type="checkbox", name="scopes")
            if e.inside("dialog") is dialog and "checked" in e.attrs] == ["workflows:read", "executions:read"]
    assert redirected(post(client, f"/settings/api/keys/{backup}/rights",
                           {"mode": "selected", "scopes": ["executions:read", "workflows:read"]}),
                      "/settings?section=api&saved=nothing_changed")
    assert redirected(post(client, f"/settings/api/keys/{backup}/rights", {"mode": "all"}),
                      "/settings?section=api&saved=api_key_rights_saved")
    assert stored_key(database, backup).scopes == ["*"]
    response = post(client, f"/settings/api/keys/{backup}/rights", {"mode": "selected"})
    assert response.status_code == 422
    page = Page(response.text)
    assert open_dialogs(page) == [f"key-{backup}-rights"]
    assert "Choose at least one area." in page.described_by(page.by_id(f"field-scopes-{backup}"))
    # A key of one's own: only its owner changes what it reads, in My account (K7).
    response = post(client, f"/settings/api/keys/{ids['key-mia']}/rights", {"mode": "all"})
    assert response.status_code == 403 and stored_key(database, ids["key-mia"]).scopes == []


def test_a_key_is_disabled_enabled_and_revoked(client, world):
    people, ids = world
    database = client.app.state.database
    grafana, token = ids["key-grafana"], ids["token-grafana"]
    bearer = {"Authorization": f"Bearer {token}"}
    page = api_page(client, people["owner"], f"&key_id={grafana}")
    assert "Whatever uses it stops working at once." in text_of(page.by_id(f"key-{grafana}-revoke"))
    assert redirected(post(client, f"/settings/api/keys/{grafana}/disable"), "/settings?section=api&saved=api_key_disabled")
    assert client.get("/api/v1/workflows", headers=bearer).status_code == 401
    page = page_of(client, "/settings?section=api")
    assert page.by_id(f"key-{grafana}-enable") is not None and page.by_id(f"key-{grafana}-disable") is None
    assert redirected(post(client, f"/settings/api/keys/{grafana}/disable"), "/settings?section=api&saved=nothing_changed")
    assert redirected(post(client, f"/settings/api/keys/{grafana}/enable"), "/settings?section=api&saved=api_key_enabled")
    assert client.get("/api/v1/workflows", headers=bearer).status_code == 200
    assert redirected(post(client, f"/settings/api/keys/{grafana}/revoke"), "/settings?section=api&saved=api_key_revoked")
    assert stored_key(database, grafana) is None
    assert client.get("/api/v1/workflows", headers=bearer).status_code == 401
    assert post(client, f"/settings/api/keys/{grafana}/revoke").status_code == 404
    assert "Key revoked." in text_of(page_of(client, "/settings?section=api&saved=api_key_revoked").toasts()[0])


def test_a_member_manages_no_key(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    last = last_event(database)
    grafana = ids["key-grafana"]
    for path in ("/settings/api/keys", f"/settings/api/keys/{grafana}/disable", f"/settings/api/keys/{grafana}/enable",
                 f"/settings/api/keys/{grafana}/revoke", f"/settings/api/keys/{grafana}/rights", "/settings/api/limit",
                 "/settings/log/api/retention"):
        response = post(client, path, {"key_name": "X", "mode": "all", "own_key_limit": "1",
                                       "log_retention_days": "1"}, page="/account")
        assert response.status_code == 403, path
    assert actions_after(database, last) == []


# --- the limit (the API log's retention: tests/test_settings_api_log.py) -------------------------------------------------------------------

def settings_events(database) -> list[dict]:
    with database.session() as db:
        return [event.details for event in db.scalars(select(AuditEvent).where(AuditEvent.action == "settings.api_changed")
                                                      .order_by(AuditEvent.id))]


def test_the_limit_of_keys_of_their_own_is_saved_from_0_to_100(client, world):
    people, _ids = world
    database = client.app.state.database
    page = api_page(client, people["admin"])
    card = page.by_id("own-keys")
    field = page.by_id("field-own_key_limit")
    assert field.inside("section") is card and field.attrs.get("value") == "5"
    assert (field.attrs.get("min"), field.attrs.get("max"), field.attrs.get("type")) == ("0", "100", "number")
    assert "Admins may always" in text_of(card)
    assert redirected(post(client, "/settings/api/limit", {"own_key_limit": "5"}),
                      "/settings?section=api&saved=nothing_changed")
    assert redirected(post(client, "/settings/api/limit", {"own_key_limit": "3"}),
                      "/settings?section=api&saved=api_limit_saved")
    assert redirected(post(client, "/settings/api/limit", {"own_key_limit": "0"}),
                      "/settings?section=api&saved=api_limit_saved")
    with database.session() as db:
        assert instance_settings.api_own_key_limit(db) == 0
    assert settings_events(database) == [{"setting": "api.own_key_limit", "from": 5, "to": 3},
                                         {"setting": "api.own_key_limit", "from": 3, "to": 0}]
    for value in ("-1", "101", "x", "", "٣"):
        response = post(client, "/settings/api/limit", {"own_key_limit": value})
        assert response.status_code == 422, value
        page = Page(response.text)
        field = page.by_id("field-own_key_limit")
        assert field.attrs.get("aria-invalid") == "true", value
        assert "Enter a whole number from 0 to 100." in page.described_by(field), value
    with database.session() as db:
        assert instance_settings.api_own_key_limit(db) == 0


def test_the_domain_refuses_a_value_out_of_range(client, world):
    people, _ids = world
    with client.app.state.database.session() as db:
        actor = db.get(User, people["owner"].id)
        for setter, value in ((instance_settings.set_api_own_key_limit, 101),
                              (instance_settings.set_api_own_key_limit, -1),
                              (instance_settings.set_api_log_retention_days, 0),
                              (instance_settings.set_api_log_retention_days, 3651)):
            with pytest.raises(ValueError):
                setter(db, value, actor=actor, ip=None)


# The usage of the keys (Settings → Log → API log): tests/test_settings_api_log.py.


# --- how to use the API ------------------------------------------------------------------------------

def test_how_to_use_the_api_shows_a_request_and_the_description(client, make_client, world):
    people, _ids = world
    page = api_page(client, people["owner"])
    card = page.by_id("how-to")
    assert 'curl -H "Authorization: Bearer fy_…" http://testserver/api/v1/workflows' in text_of(card)
    assert [a.attrs.get("href") for a in page.find("a") if a.inside("section") is card] == ["/api/v1/openapi.json"]
    assert "Keys only read" in text_of(card)
    public = make_client(public_origin="https://flowyard.example.com")
    sign_in(public, people["owner"])
    card = page_of(public, "/settings?section=api").by_id("how-to")
    assert "https://flowyard.example.com/api/v1/workflows" in text_of(card)


# --- a hostile translation -------------------------------------------------------------------------------

def test_a_hostile_translation_is_escaped_in_every_section_and_in_my_account(client, world, monkeypatch):
    from tests.test_settings_api_log import fill_log
    from tests.test_translation_attack import ESCAPED, RAW, attack_translation

    people, ids = world
    fill_log(client.app.state.database, ids, count=2)  # tests/test_settings_api_log.py
    sign_in(client, people["owner"])
    location = post(client, "/settings/api/keys", {"key_name": "Fresh", "mode": "all"}).headers["location"]
    own = post(client, "/account/api-keys", {"key_name": "Mine", "key_password": PASSWORD}, page="/account").headers["location"]
    with client.app.state.database.session() as db:
        db.get(User, people["owner"].id).language = "cs"
    monkeypatch.setitem(i18n.TRANSLATIONS, "cs", attack_translation())
    for path in ("/settings?section=users", "/settings?section=groups", "/settings?section=api",
                 "/settings?section=log&log_kind=api", location,
                 "/account", own, "/settings?section=users&saved=user_created"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert RAW not in response.text and ESCAPED in response.text, path
