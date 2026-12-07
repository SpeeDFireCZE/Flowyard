# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Secret stores (plan 24, Task 2): New, Edit, Test and Delete for admins; how Flowyard signs in
there never on the page."""
from __future__ import annotations

import re

import pytest

from tests._world import build, sign_in
from tests.fakes import vaults


@pytest.fixture
def vault():
    world = vaults.Vault()
    server, address = vaults.start(world)
    yield world, address
    server.shutdown()
    server.server_close()


def csrf(client, path):
    return re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text).group(1)


def test_an_admin_makes_tests_edits_and_deletes_a_connection(client, vault):
    _world, address = vault
    people, _ids = build(client.app.state.database)
    sign_in(client, people["mia"])
    assert client.get("/settings?section=secret-stores").status_code == 403
    sign_in(client, people["owner"])
    page = "/settings?section=secret-stores"
    assert "New connection" in client.get(page).text
    answer = client.post("/settings/secret-stores", data={
        "csrf_token": csrf(client, page), "name": "Company Vault", "kind": "vault", "address": address,
        "mount": "secret", "production_path": "flowyard/production", "uat_path": "flowyard/uat", "auth": "token",
        "token": "vault-t0ken"}, follow_redirects=False)
    assert answer.status_code == 303 and "saved=secret_store_created" in answer.headers["location"]
    shown = client.get(page).text
    assert "Company Vault" in shown and "vault-t0ken" not in shown
    store = int(re.search(r'id="store-(\d+)"', shown).group(1))
    tested = client.post(f"/settings/secret-stores/{store}/test", data={"csrf_token": csrf(client, page)}).text
    assert "It works" in tested
    client.post(f"/settings/secret-stores/{store}", data={"csrf_token": csrf(client, page), "name": "Company Vault",
                                                          "address": address, "auth": "token", "token": ""})
    assert "It works" in client.post(f"/settings/secret-stores/{store}/test", data={"csrf_token": csrf(client, page)}).text
    refused = client.post("/settings/secret-stores", data={"csrf_token": csrf(client, page), "name": "Company Vault",
                                                           "kind": "vault", "address": "nowhere", "auth": "token"})
    assert refused.status_code == 422 and "Another connection has this name." in refused.text
    assert client.post(f"/settings/secret-stores/{store}/delete", data={"csrf_token": csrf(client, page)},
                       follow_redirects=False).status_code == 303
    assert "Company Vault" not in client.get(page).text


def test_editing_a_connection_shows_only_the_fields_of_its_kind(client):
    """The owner, 30. 11.: editing an Infisical connection showed Vault's fields too (its kind is fixed, so no list of
    kinds told the page's script what to hide); New still has both, its list choosing."""
    from flowyard.secrets import connections

    people, _ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        store = connections.create(db, people["owner"], client.app.state.secret_box, name="Company Infisical",
                                   kind="infisical", values={"site": "https://infisical.example.com", "project_id": "p1",
                                                             "client_id": "c1", "client_secret": "s1"}).id
    sign_in(client, people["owner"])
    page = client.get("/settings?section=secret-stores").text
    edit = page.split(f'action="/settings/secret-stores/{store}"', 1)[1].split("</form>", 1)[0]
    assert 'name="site"' in edit and 'name="client_id"' in edit
    assert 'data-store-of="vault"' not in edit and 'name="address"' not in edit and 'name="mount"' not in edit
    new = page.split('action="/settings/secret-stores"', 1)[1].split("</form>", 1)[0]
    assert 'data-store-of="infisical"' in new and 'data-store-of="vault"' in new
    with client.app.state.database.session() as db:
        vault = connections.create(db, people["owner"], client.app.state.secret_box, name="Company Vault", kind="vault",
                                   values={"address": "https://vault.example.com", "auth": "token", "token": "t"}).id
    page = client.get("/settings?section=secret-stores").text
    edit = page.split(f'action="/settings/secret-stores/{vault}"', 1)[1].split("</form>", 1)[0]
    assert 'name="address"' in edit and 'data-auth-of="approle"' in edit  # its own sign-ins, chosen by its list
    assert 'data-store-of="infisical"' not in edit and 'name="site"' not in edit and 'name="client_id"' not in edit
