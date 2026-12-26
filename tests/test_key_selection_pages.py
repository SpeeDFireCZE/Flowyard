# SPDX-License-Identifier: AGPL-3.0-or-later
"""Choosing the projects and workflows of a key in the dialogs (design of the key selection, K1, K4,
K5, K7, K8): Settings → API (service keys: the team projects and their workflows) and My account
(keys of one's own: what the user's lists hold), when the key is made and later in Rights; what is
not offered cannot be chosen by a forged form; the list of keys says what a key is limited to.

The people and projects are those of tests/test_settings_users.py: Olivia (owner), Adam (admin),
Mia and Otto (members); Finance (team, Invoices; Mia an owner too) and Marketing (team, Mia its
owner); the personal projects hold Plan (Olivia's), Notes (Mia's) and List (Otto's)."""
from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from flowyard import api_keys, key_selection
from flowyard.models import ApiKey, User
from flowyard.principals import KeyLimit
from tests._world import sign_in
from tests.test_settings_users import PASSWORD, build_settings_world, page_of, post, redirected, text_of


@pytest.fixture
def world(client):
    return build_settings_world(client.app.state.database)


def offered(page, dialog_id: str, name: str) -> list[int]:
    return [int(box.attrs["value"]) for box in page.find("input", name=name)
            if box.inside("dialog", id=dialog_id) is not None]


def key_named(database, name: str) -> ApiKey:
    with database.session() as db:
        key = db.scalar(select(ApiKey).where(ApiKey.name == name))
        return key, key_selection.limit_of(db, key) if key is not None else None


# --- service keys (Settings → API) ---------------------------------------------------------------------

def test_a_service_key_is_offered_the_team_projects_and_their_workflows(client, world):
    people, ids = world
    sign_in(client, people["owner"])
    page = page_of(client, "/settings?section=api")
    assert sorted(offered(page, "new-key", "projects")) == sorted([ids["finance"], ids["marketing"]])
    assert offered(page, "new-key", "workflows") == [ids["Invoices"]]
    filter_box = [e for e in page.find("input", type="search") if e.inside("dialog", id="new-key") is not None]
    assert filter_box and filter_box[0].attrs.get("data-filter-list")


def test_a_service_key_made_with_a_selection(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["admin"])
    response = post(client, "/settings/api/keys", {"key_name": "Reports", "mode": "selected",
                                                   "scopes": ["workflows:read"], "projects": [str(ids["marketing"])],
                                                   "workflows": [str(ids["Invoices"])]})
    assert response.status_code == 303
    _key, limit = key_named(database, "Reports")
    assert limit == KeyLimit(frozenset({ids["marketing"]}), frozenset({ids["Invoices"]}))
    row = [r for r in page_of(client, "/settings?section=api").find("tr", cls="key-row") if "Reports" in text_of(r)][0]
    assert "1 project" in text_of(row) and "1 workflow" in text_of(row)


def test_everything_ignores_a_selection_sent_along(client, world):
    people, ids = world
    sign_in(client, people["admin"])
    post(client, "/settings/api/keys", {"key_name": "All", "mode": "all", "projects": [str(ids["finance"])]})
    _key, limit = key_named(client.app.state.database, "All")
    assert limit is None


@pytest.mark.parametrize("field", ["projects", "workflows"])
def test_a_forged_choice_is_refused_at_its_field(client, world, field):
    """Review Focus 3: Mia's personal project and Olivia's workflow are never offered to a service key."""
    people, ids = world
    sign_in(client, people["admin"])
    value = str(ids["mia"]) if field == "projects" else str(ids["Plan"])
    response = post(client, "/settings/api/keys", {"key_name": "Forged", "mode": "selected", "scopes": ["workflows:read"],
                                                   field: [value]})
    assert response.status_code == 422
    assert re.search(rf'id="[^"]*{field}[^"]*-error"', response.text)
    assert key_named(client.app.state.database, "Forged")[0] is None


def test_the_rights_dialog_changes_the_selection(client, world):
    people, ids = world
    database = client.app.state.database
    with database.session() as db:
        key, _token = api_keys.create_service(db, db.get(User, people["owner"].id), name="Later", scopes=["*"])
        key_id = key.id
    sign_in(client, people["owner"])
    page = page_of(client, f"/settings?section=api&key_id={key_id}")
    assert sorted(offered(page, f"key-{key_id}-rights", "projects")) == sorted([ids["finance"], ids["marketing"]])
    data = {"mode": "selected", "scopes": ["workflows:read"], "workflows": [str(ids["Invoices"])]}
    assert redirected(post(client, f"/settings/api/keys/{key_id}/rights", data),
                      "/settings?section=api&saved=api_key_rights_saved")
    assert redirected(post(client, f"/settings/api/keys/{key_id}/rights", data),
                      "/settings?section=api&saved=nothing_changed")
    page = page_of(client, f"/settings?section=api&key_id={key_id}")
    ticked = [int(box.attrs["value"]) for box in page.find("input", name="workflows")
              if "checked" in box.attrs and box.inside("dialog", id=f"key-{key_id}-rights") is not None]
    assert ticked == [ids["Invoices"]]


# --- keys of one's own (My account) -------------------------------------------------------------------

def test_an_own_key_is_offered_what_its_owner_sees(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    with client.app.state.database.session() as db:
        db.get(User, people["mia"].id).api_keys_override = "allow"
    page = page_of(client, "/account")
    assert sorted(offered(page, "new-key", "projects")) == sorted([ids["mia"], ids["finance"], ids["marketing"]])
    assert sorted(offered(page, "new-key", "workflows")) == sorted([ids["Notes"], ids["Invoices"]])


def test_an_own_key_made_with_a_selection_and_changed_later(client, world):
    people, ids = world
    database = client.app.state.database
    with database.session() as db:
        db.get(User, people["mia"].id).api_keys_override = "allow"
    sign_in(client, people["mia"])
    response = post(client, "/account/api-keys", {"key_password": PASSWORD, "key_name": "Mine", "mode": "selected", "scopes": ["workflows:read"],
                                                  "projects": [str(ids["mia"])]}, page="/account")
    assert response.status_code == 303
    key, limit = key_named(database, "Mine")
    assert limit == KeyLimit(frozenset({ids["mia"]}), frozenset())
    row = [r for r in page_of(client, "/account").find("tr", cls="key-row") if "Mine" in text_of(r)][0]
    assert "1 project" in text_of(row)
    assert redirected(post(client, f"/account/api-keys/{key.id}/rights",
                           {"mode": "all"}, page="/account"), "/account?saved=own_key_rights_saved")
    assert key_named(database, "Mine")[1] is None


def test_an_own_key_refuses_what_its_owner_does_not_see(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        db.get(User, people["mia"].id).api_keys_override = "allow"
    sign_in(client, people["mia"])
    response = post(client, "/account/api-keys", {"key_password": PASSWORD, "key_name": "Forged", "mode": "selected", "scopes": ["workflows:read"],
                                                  "projects": [str(ids["owner"])]}, page="/account")
    assert response.status_code == 422
    assert key_named(client.app.state.database, "Forged")[0] is None


def test_nobody_changes_the_rights_of_another_ones_key(client, world):
    people, ids = world
    database = client.app.state.database
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        mia.api_keys_override = "allow"
        key, _token = api_keys.create_personal(db, mia, name="Mias")
        key_id = key.id
    sign_in(client, people["otto"])
    response = post(client, f"/account/api-keys/{key_id}/rights", {"mode": "selected", "scopes": ["workflows:read"]},
                    page="/account")
    assert response.status_code in (403, 404)
    assert key_named(database, "Mias")[1] is None


def test_my_account_draws_the_rights_of_the_key_its_address_names(client, world):
    """Review M14: one Rights dialog, of the key named (?key_rights=<id>), not one list per key."""
    people, _ids = world
    database = client.app.state.database
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        mia.api_keys_override = "allow"
        first = api_keys.create_personal(db, mia, name="First")[0].id
        api_keys.create_personal(db, mia, name="Second")
    sign_in(client, people["mia"])
    page = page_of(client, "/account")
    assert not [d for d in page.find("dialog") if (d.attrs.get("id") or "").endswith("-rights")]
    assert page.find("a", href=f"/account?key_rights={first}#own-key-{first}-rights")
    named = page_of(client, f"/account?key_rights={first}")
    assert [d.attrs.get("id") for d in named.find("dialog") if (d.attrs.get("id") or "").endswith("-rights")] == \
        [f"own-key-{first}-rights"]


@pytest.mark.parametrize("field", ["projects", "workflows"])
def test_the_error_summary_leads_to_the_selection(client, world, field):
    """Review M2: the summary's link to a refused choice goes to an element that takes the focus."""
    people, ids = world
    sign_in(client, people["admin"])
    value = str(ids["mia"]) if field == "projects" else str(ids["Plan"])
    response = post(client, "/settings/api/keys", {"key_name": "Forged", "mode": "selected", "scopes": ["workflows:read"],
                                                   field: [value]})
    targets = re.findall(r'href="#(field-[^"]+)"', response.text)
    assert any(field in target for target in targets)
    for target in targets:
        assert re.search(rf'id="{target}"[^>]*tabindex="-1"', response.text), target


def test_a_limit_stays_on_the_owner_when_the_session_reads_it_again(client, world):
    """Review M13 (ruling): the limit of a personal key lives on the owner's object in the request's
    session; reading the owner again in that session, or expiring it, keeps the very same object."""
    from flowyard.principals import key_limit_of

    people, ids = world
    with client.app.state.database.session() as db:
        owner = db.get(User, people["mia"].id)
        owner.key_limit = KeyLimit(frozenset({ids["mia"]}), frozenset())
        db.expire_all()
        again = db.get(User, people["mia"].id)
        db.refresh(again)
        assert again is owner and key_limit_of(again) == KeyLimit(frozenset({ids["mia"]}), frozenset())


def test_the_rights_dialog_says_what_it_keeps_unseen(client, world):
    """Review I1: a choice in the trash is not offered, the dialog says it stays, and a save keeps it."""
    from flowyard import workflows

    people, ids = world
    database = client.app.state.database
    with database.session() as db:
        olivia = db.get(User, people["owner"].id)
        key_id = api_keys.create_service(db, olivia, name="Kept", scopes=["workflows:read"],
                                         workflow_ids=[ids["Invoices"]])[0].id
        workflows.delete(db, olivia, ids["Invoices"])
    sign_in(client, people["owner"])
    page = page_of(client, f"/settings?section=api&key_id={key_id}")
    dialog = [d for d in page.find("dialog") if d.attrs.get("id") == f"key-{key_id}-rights"][0]
    assert "1 choice not shown here" in text_of(dialog)
    post(client, f"/settings/api/keys/{key_id}/rights", {"mode": "selected", "scopes": ["workflows:read"]})
    assert key_named(database, "Kept")[1] == KeyLimit(frozenset(), frozenset({ids["Invoices"]}))
