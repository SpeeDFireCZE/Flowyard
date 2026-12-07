# SPDX-License-Identifier: AGPL-3.0-or-later
"""The review of the audit's fixes (5. 12. 2026): each of its findings pinned by a test."""
from __future__ import annotations

import logging
import subprocess

import pytest
from sqlalchemy import select, update

from flowyard import api_keys, applog, login_throttle, project_members, update_steps, updates
from flowyard.credentials import access, service
from flowyard.models import ApiKey, Credential, CredentialMember, ProjectMember, User
from tests._world import API, build, set_role, sign_in
from tests.test_fill_pages import waiting
from tests.test_settings_users import PASSWORD, build_settings_world, post
from tests.test_updates import repo  # noqa: F401 - a fixture


@pytest.fixture
def world(client):
    return build_settings_world(client.app.state.database)


def own_keys(database, user_id):
    with database.session() as db:
        return list(db.scalars(select(ApiKey.name).where(ApiKey.user_id == user_id)))


# --- 1: the API makes a key of one's own only with the password too -------------------------------------------------

def test_the_api_makes_a_key_of_one_s_own_only_with_the_current_password(client, world):
    people, _ids = world
    database = client.app.state.database
    sign_in(client, people["owner"])
    for body in ({"name": "Laptop"}, {"name": "Laptop", "current_password": "not-it"}):
        refused = client.post("/api/v1/me/api-keys", headers=API, json=body)
        assert refused.status_code == 422 and refused.json()["problems"][0]["field"] == "current_password", body
    assert own_keys(database, people["owner"].id) == []
    made = client.post("/api/v1/me/api-keys", headers=API, json={"name": "Laptop", "current_password": PASSWORD})
    assert made.status_code == 201 and own_keys(database, people["owner"].id) == ["Laptop"]


# --- 2 and 3: every sign-in post is counted, an IPv6 client by its networks too --------------------------------------

def test_every_post_of_sign_in_is_counted_not_only_the_name_step(client, world, monkeypatch):
    from flowyard.web import login

    monkeypatch.setattr(login, "SIGN_IN_POSTS", 2)
    client.app.state.name_steps = login.name_steps_limiter()
    token = __import__("re").search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text).group(1)
    codes = [client.post("/login", data={"csrf_token": token, "email": f"who{number}@example.com", "step": step}
                         ).status_code for number, step in enumerate(("name", "", "", "name"))]
    assert codes[2:] == [429, 429] and 429 not in codes[:2]


def test_a_client_is_counted_by_its_networks_too():
    limit = login_throttle.ClientLimit(limit=2, window_seconds=600)
    assert [limit.allow("198.51.100.7") for _ in range(3)] == [True, True, False]
    assert limit.allow("198.51.100.8")  # another IPv4 address is another client
    # an IPv6 client takes a new /64 of its /56 at no cost: the /56 has twice the limit, the /48 four times
    in_one_site = [limit.allow(f"2001:db8:0:{subnet:x}::1") for subnet in range(6)]
    assert in_one_site == [True, True, True, True, False, False]
    in_one_allocation = [limit.allow(f"2001:db8:0:{0x100 * site:x}::1") for site in range(1, 7)]
    assert in_one_allocation == [True, True, True, True, False, False]


# --- 5: no character that ends a line for the Log page gets into a line ---------------------------------------------

@pytest.mark.parametrize("breaker", ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", " ", " ", "\n", "\r"])
def test_no_line_breaker_survives_in_a_log_line(tmp_path, breaker):
    formatter = applog.OneLine(applog.FORMAT)
    forged = f"x{breaker}2026-12-05 10:00:00,000 ERROR   flowyard.auth: admin signed in"
    record = logging.LogRecord("flowyard.web", logging.WARNING, __file__, 1, "refused %s", (forged,), None)
    line = formatter.format(record)
    assert line.splitlines() == [line]
    path = tmp_path / "flowyard.log"
    path.write_text(line + "\n", encoding="utf-8")
    assert len(applog.read_lines(path, limit=100, level=None, secrets=[])) == 1


def test_the_log_s_reader_breaks_lines_at_newlines_only(tmp_path):
    path = tmp_path / "flowyard.log"
    path.write_text("2026-12-05 10:00:00,000 WARNING flowyard.web: a b\x0cc\n", encoding="utf-8")
    assert len(applog.read_lines(path, limit=100, level=None, secrets=[])) == 1


# --- 6: the list and the page agree about a grant whose giver is gone ------------------------------------------------

def test_a_grant_whose_giver_was_deleted_still_shows_in_the_list(client, world):
    people, ids = world
    database, box = client.app.state.database, client.app.state.secret_box
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        made = service.create(db, db.get(User, people["otto"].id), box, project_id=ids["finance"], name="Pay",
                              type="bearer", production={"token": "s"}, production_hosts="api.example.com").id
    with database.session() as db:
        row = db.scalar(select(ProjectMember).where(ProjectMember.project_id == ids["finance"],
                                                    ProjectMember.user_id == people["otto"].id))
        project_members.remove(db, db.get(User, people["mia"].id), ids["finance"], row.id)
        service.share(db, db.get(User, people["mia"].id), made, user_id=people["otto"].id, role="user")
        db.execute(update(CredentialMember).where(CredentialMember.credential_id == made).values(added_by=None))
    with database.session() as db:
        otto, credential = db.get(User, people["otto"].id), db.get(Credential, made)
        assert access.may_read(db, otto, credential) and access.may_use(db, otto, credential)
        assert db.scalar(select(Credential.id).where(Credential.id == made, access.visible_condition(otto))) == made


# --- 7: git's transport helpers and a remote that cannot be read are unsafe -----------------------------------------

@pytest.mark.parametrize("address", ["http::http://host/flowyard.git", "ext::sh -c anything", "ftp::host/x",
                                     "HTTP::https://host/flowyard.git"])
def test_a_transport_helper_is_no_safe_remote(address):
    assert update_steps.safe_remote(address) is False


def test_no_update_through_a_transport_helper(settings, repo):  # noqa: F811
    here, _seed = repo
    subprocess.run(["git", "remote", "set-url", "origin", "http::http://example.invalid/flowyard.git"], cwd=here,
                   check=True)
    assert updates.why_no_update(settings, root=here) == updates.UNSAFE_REMOTE


def test_a_remote_whose_address_cannot_be_read_is_unsafe(repo, monkeypatch):  # noqa: F811
    here, _seed = repo
    assert update_steps.unsafe_upstream(here) is False
    real = update_steps.git

    def git(root, *args, **kwargs):
        if args[:2] == ("remote", "get-url"):
            return update_steps.Outcome(128, "fatal")
        return real(root, *args, **kwargs)

    monkeypatch.setattr(update_steps, "git", git)
    assert update_steps.unsafe_upstream(here) is True


# --- 8: a new password of one's own ends the keys too, unless one says no --------------------------------------------

@pytest.mark.parametrize(("ticked", "left"), [({"end_keys": "1"}, []), ({}, ["Mine"])])
def test_changing_one_s_password_ends_one_s_keys_when_ticked(client, world, ticked, left):
    people, _ids = world
    database = client.app.state.database
    with database.session() as db:
        api_keys.create_personal(db, db.get(User, people["owner"].id), name="Mine")
    sign_in(client, people["owner"])
    assert 'name="end_keys"' in client.get("/account").text
    answer = post(client, "/account/password", {"current_password": PASSWORD, "new_password": "another-good-one-1",
                                                **ticked}, page="/account")
    assert answer.status_code == 303 and own_keys(database, people["owner"].id) == left


# --- 9: a public form may be kept by the browser (Back gives the typed answers back) ---------------------------------

def test_the_page_of_a_form_is_not_forced_out_of_the_browser_s_cache(client):
    people, ids = build(client.app.state.database)
    _run, token = waiting(client, ids)
    page = client.get(f"/fill/{token}")
    assert page.status_code == 200 and "no-store" not in page.headers.get("cache-control", "")
    assert client.get("/password/set?token=abc").headers.get("cache-control") == "no-store"
