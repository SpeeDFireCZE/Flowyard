# SPDX-License-Identifier: AGPL-3.0-or-later
"""The security audit of 5. 12. 2026, part 1 (identity): each finding pinned by a test."""
from __future__ import annotations

import logging

import pytest
from sqlalchemy import select

from flowyard import api_keys, instance_settings, password_links, users_admin
from flowyard.models import ApiKey, PasswordLink, User
from tests._world import sign_in
from tests.test_settings_users import PASSWORD, build_settings_world, post


@pytest.fixture
def world(client):
    return build_settings_world(client.app.state.database)


def own_keys(database, user_id):
    with database.session() as db:
        return list(db.scalars(select(ApiKey.name).where(ApiKey.user_id == user_id)))


def _a_key(database, user):
    with database.session() as db:
        api_keys.create_personal(db, db.get(User, user.id), name="Mine")


# --- I1: a key of one's own never outlives what answers a stolen session ------------------------------------------

def test_a_key_of_one_s_own_is_made_only_with_the_current_password(client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    for wrong in ({}, {"key_password": "not-it"}):
        refused = post(client, "/account/api-keys", {"key_name": "Mine", **wrong}, page="/account")
        assert refused.status_code == 422 and own_keys(client.app.state.database, people["owner"].id) == []
    made = post(client, "/account/api-keys", {"key_name": "Mine", "key_password": PASSWORD}, page="/account")
    assert made.status_code == 303 and own_keys(client.app.state.database, people["owner"].id) == ["Mine"]


def test_a_new_password_by_link_or_by_an_admin_ends_the_account_s_keys(client, world):
    people, _ids = world
    database = client.app.state.database
    _a_key(database, people["owner"])
    with database.session() as db:
        token = password_links.make(db, db.get(User, people["owner"].id), "reset", actor=None)
        password_links.use(db, token, "another-good-password-1", "another-good-password-1", ip=None)
    assert own_keys(database, people["owner"].id) == []
    _a_key(database, people["admin"])
    with database.session() as db:
        users_admin.set_password(db, db.get(User, people["owner"].id), people["admin"].id, "set-by-an-admin-1")
    assert own_keys(database, people["admin"].id) == []
    _a_key(database, people["admin"])
    with database.session() as db:
        users_admin.revoke_sessions(db, db.get(User, people["owner"].id), people["admin"].id)
    assert own_keys(database, people["admin"].id) == []  # signed out everywhere: its keys too


def test_with_local_sign_in_off_a_local_member_s_key_stops(client, world):
    people, _ids = world
    database = client.app.state.database
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        mia.api_keys_override = "allow"
        db.flush()
        assert api_keys.may_own_keys(db, mia)
        instance_settings.set(db, instance_settings.LOCAL_SIGN_IN_KEY, "0")
        assert not api_keys.may_own_keys(db, mia)
        assert api_keys.may_own_keys(db, db.get(User, people["owner"].id))  # the admins still sign in


# --- I2: starts of a sign-in through a provider are counted per client ---------------------------------------------

def test_starts_through_a_provider_are_limited_per_client(client, monkeypatch):
    from flowyard.web import auth_oidc

    monkeypatch.setattr(auth_oidc, "START_LIMIT", 3)
    client.app.state.oidc_starts = auth_oidc.starts_limiter()
    monkeypatch.setattr(auth_oidc, "_provider", lambda db, provider_id: None)  # no provider: 404 until the limit
    codes = [client.get("/auth/oidc/1/start").status_code for _ in range(5)]
    assert codes == [404, 404, 404, 429, 429]


# --- M1: the name step of sign-in is counted too -------------------------------------------------------------------

def test_the_name_step_is_counted(client, world, monkeypatch):
    from flowyard.web import login

    monkeypatch.setattr(login, "SIGN_IN_POSTS", 3)
    client.app.state.name_steps = login.name_steps_limiter()
    token = __import__("re").search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text).group(1)
    codes = [client.post("/login", data={"csrf_token": token, "email": f"who{number}@example.com", "step": "name"}
                         ).status_code for number in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3:] == [429, 429]


# --- M2: forwarded addresses from a proxy that is not trusted are said once ----------------------------------------

def test_an_untrusted_proxy_is_said_once(client, caplog):
    from flowyard import web

    from starlette.testclient import TestClient

    web.forget_proxy_warning()
    behind = TestClient(client.app, client=("10.0.0.5", 40000))
    with caplog.at_level(logging.WARNING):
        client.get("/healthz", headers={"X-Forwarded-For": "203.0.113.9"})  # not an address: nothing said
        for _ in range(3):
            behind.get("/healthz", headers={"X-Forwarded-For": "203.0.113.9"})
    said = [record for record in caplog.records if "FLOWYARD_TRUSTED_PROXIES" in record.getMessage()]
    assert len(said) == 1


# --- M3: a second asking within minutes keeps the first link --------------------------------------------------------

def test_a_second_asking_keeps_the_first_link(client, world):
    people, _ids = world
    database = client.app.state.database
    password_links.forget_limits()
    with database.session() as db:
        email = db.get(User, people["mia"].id).email
        first = password_links.forgot(db, email, public_origin="https://flow.example", ip="198.51.100.7")
        kept = db.scalar(select(PasswordLink.token_hash).where(PasswordLink.user_id == people["mia"].id))
        second = password_links.forgot(db, email, public_origin="https://flow.example", ip="198.51.100.8")
        assert first is not None and second is not None
        alive = set(db.scalars(select(PasswordLink.token_hash).where(PasswordLink.user_id == people["mia"].id)))
        assert kept in alive and len(alive) == 2  # asking again cancels nothing
