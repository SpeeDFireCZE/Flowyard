# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forms of a credential kept in a vault (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 4):
"Values kept in", a secret field from the vault chosen among the secrets of the project or workflow (names
only), the page saying where each value comes from; never a value on a page."""
from __future__ import annotations

import re

import pytest

from flowyard.models import Project
from flowyard.secrets import connections, keys
from tests._world import build, sign_in
from tests.fakes import vaults


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    fake = vaults.Vault()
    server, address = vaults.start(fake)
    with client.app.state.database.session() as db:
        ids["store"] = connections.create(db, people["owner"], client.app.state.secret_box, name="Company Vault",
                                          kind="vault", values={"address": address, "auth": "token",
                                                                "token": "vault-t0ken"}).id
        finance_key = keys.key_of(db, db.get(Project, ids["finance"]))
        other_key = keys.key_of(db, db.get(Project, ids["mia"]))
    fake.put("flowyard/production/shared", {"token": "shared-tok"}, {"flowyard": finance_key})
    fake.put("flowyard/production/mine", {"token": "mine-tok"}, {"flowyard": other_key})
    yield client, people, ids, fake
    server.shutdown()
    server.server_close()


def csrf(client, path):
    return re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text).group(1)


def test_the_new_form_chooses_where_values_are_kept_and_a_secret_of_the_project(world):
    client, people, ids, fake = world
    sign_in(client, people["mia"])
    page = client.get("/credentials").text
    assert re.search(r'<select name="store"[^>]*>\s*<option value="" selected>Flowyard</option>\s*'
                     rf'<option value="{ids["store"]}">Company Vault</option>', page)
    assert 'name="production_token__ref"' in page and 'name="production_name__ref"' not in page  # secret fields only
    listed = client.get(f"/credentials/secrets?store={ids['store']}&project={ids['finance']}").json()
    assert listed == {"production": ["shared#token"], "uat": []}  # never another project's, never a value
    assert client.get(f"/credentials/secrets?store={ids['store']}&project={ids['owner']}").status_code == 404
    answer = client.post("/credentials", data={
        "csrf_token": csrf(client, "/credentials"), "project": str(ids["finance"]), "whole_project": "on",
        "name": "Shared token", "type": "bearer", "production_hosts": "api.example.com", "store": str(ids["store"]), "production_token": "",
        "production_token__ref": "shared#token"}, follow_redirects=False)
    assert answer.status_code == 303
    shown = client.get(answer.headers["location"]).text
    assert "Values kept in: Company Vault" in shown and "token (from the vault: shared#token)" in shown
    assert "shared-tok" not in shown and "vault-t0ken" not in shown


def test_edit_moves_the_values_and_says_where_they_are(world):
    client, people, ids, fake = world
    sign_in(client, people["mia"])
    answer = client.post("/credentials", data={
        "csrf_token": csrf(client, "/credentials"), "project": str(ids["finance"]), "whole_project": "on",
        "name": "Typed", "type": "bearer", "production_hosts": "api.example.com", "store": str(ids["store"]), "production_token": "typed-s3cret"},
        follow_redirects=False)
    page = answer.headers["location"].split("?")[0]
    made = page.rsplit("/", 1)[1]
    own = lambda: [entry["data"] for entry in fake.entries.values() if entry["custom_metadata"].get("flowyard_own")]  # noqa: E731
    assert own() == [{"token": "typed-s3cret"}]
    shown = client.get(page).text
    assert re.search(rf'<option value="{ids["store"]}" selected>Company Vault</option>', shown)
    assert "token (kept in the vault)" in shown and "typed-s3cret" not in shown
    client.post(page, data={"csrf_token": csrf(client, page), "name": "Typed", "whole_project": "on", "store": "", "production_hosts": "api.example.com"})
    assert own() == [] and "Values kept in: Flowyard" in client.get(page).text and made


def test_a_refused_form_keeps_its_vault_a_failing_vault_is_said_and_deleting_can_go_on(world):
    """Review of plan 24, minors 3, 5 and 6."""
    client, people, ids, fake = world
    sign_in(client, people["mia"])
    refused = client.post("/credentials", data={
        "csrf_token": csrf(client, "/credentials"), "project": str(ids["finance"]), "whole_project": "on",
        "name": "", "type": "bearer", "production_hosts": "api.example.com", "store": str(ids["store"]), "production_token": "t"})
    assert refused.status_code == 422 and re.search(rf'<option value="{ids["store"]}" selected>Company Vault', refused.text)
    answer = client.post("/credentials", data={
        "csrf_token": csrf(client, "/credentials"), "project": str(ids["finance"]), "whole_project": "on",
        "name": "Typed", "type": "bearer", "production_hosts": "api.example.com", "store": str(ids["store"]), "production_token": "typed-s3cret"},
        follow_redirects=False)
    page = answer.headers["location"].split("?")[0]
    second = client.post("/credentials", data={
        "csrf_token": csrf(client, "/credentials"), "project": str(ids["finance"]), "whole_project": "on",
        "name": "Second", "type": "bearer", "production_hosts": "api.example.com", "store": str(ids["store"]), "production_token": "second-s3cret"},
        follow_redirects=False).headers["location"].split("?")[0]
    fake.token = "changed"  # the vault refuses Flowyard from now on
    moved = client.post(page, data={"csrf_token": csrf(client, page), "name": "Typed", "whole_project": "on", "store": "", "production_hosts": "api.example.com",
                                    "production_token": "new-s3cret"}, follow_redirects=False)
    assert "saved=credential_saved_left_in_vault" in moved.headers["location"]
    assert "could not be deleted" in client.get(moved.headers["location"]).text
    assert client.post(f"{second}/delete", data={"csrf_token": csrf(client, second)}).status_code == 422
    assert client.post(f"{second}/delete", data={"csrf_token": csrf(client, second), "even_if_vault_fails": "on"},
                       follow_redirects=False).status_code == 303


def test_who_lists_a_vault_s_secrets_and_who_manages_its_connections(world):
    """Review of plan 24, minors 8 and 13: an editor of the project lists names (no key made on a GET); a reader,
    an outsider and a member nobody made admin get nothing."""
    client, people, ids, fake = world
    from flowyard.models import SecretKey
    from sqlalchemy import func, select
    from tests._world import set_role

    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    with client.app.state.database.session() as db:
        before = db.scalar(select(func.count()).select_from(SecretKey))
    asked = f"/credentials/secrets?store={ids['store']}&project={ids['finance']}"
    for who, status in (("mia", 200), ("otto", 404), ("admin", 404)):
        sign_in(client, people[who])
        assert client.get(asked).status_code == status, who
    sign_in(client, people["mia"])
    client.get(f"/credentials/secrets?store={ids['store']}&project={ids['mia']}")
    with client.app.state.database.session() as db:
        assert db.scalar(select(func.count()).select_from(SecretKey)) == before  # no key made on a GET
    for path in ("/settings/secret-stores", f"/settings/secret-stores/{ids['store']}",
                 f"/settings/secret-stores/{ids['store']}/test", f"/settings/secret-stores/{ids['store']}/delete"):
        assert client.post(path, data={"csrf_token": csrf(client, "/credentials")}).status_code == 403, path


# --- the owner, 7. 12.: the default place, the choice turned off, where each is kept, an admin's move ------------

def test_the_admin_s_place_is_chosen_first_and_with_the_choice_off_not_offered(world):
    client, people, ids, _fake = world
    sign_in(client, people["owner"])
    saved = client.post("/settings/secret-stores/policy", data={
        "csrf_token": csrf(client, "/settings?section=secret-stores"), "store": str(ids["store"])},
        follow_redirects=False)
    assert saved.status_code == 303
    settings = client.get("/settings?section=secret-stores").text
    assert re.search(rf'<option value="{ids["store"]}" selected>Company Vault</option>', settings)
    sign_in(client, people["mia"])
    page = client.get("/credentials").text
    assert re.search(rf'<select name="store"[^>]*>\s*<option value="">Flowyard</option>\s*'
                     rf'<option value="{ids["store"]}" selected>Company Vault</option>', page)
    sign_in(client, people["owner"])
    client.post("/settings/secret-stores/policy", data={
        "csrf_token": csrf(client, "/settings?section=secret-stores"), "store": str(ids["store"]), "locked": "on"})
    sign_in(client, people["mia"])
    page = client.get("/credentials").text
    assert '<select name="store"' not in page and "Values kept in: Company Vault" in page
    sign_in(client, people["owner"])
    assert '<select name="store"' in client.get("/credentials").text  # an admin still chooses


def test_the_list_says_where_each_is_kept_and_an_admin_moves_one(world):
    client, people, ids, fake = world
    sign_in(client, people["mia"])
    made = client.post("/credentials", data={
        "csrf_token": csrf(client, "/credentials"), "project": str(ids["finance"]), "whole_project": "on",
        "name": "Pay", "type": "bearer", "production_hosts": "api.example.com", "store": "",
        "production_token": "s3cret-tok"}, follow_redirects=False)
    credential = int(made.headers["location"].split("?")[0].rsplit("/", 1)[1])
    listed = client.get("/credentials").text
    assert re.search(r'data-label="Kept in"[^>]*>\s*Flowyard', listed)
    assert f'action="/credentials/{credential}/move"' not in listed  # only an admin moves one
    sign_in(client, people["owner"])
    listed = client.get("/credentials").text
    assert f'action="/credentials/{credential}/move"' in listed
    moved = client.post(f"/credentials/{credential}/move", data={"csrf_token": csrf(client, "/credentials"),
                                                                 "store": str(ids["store"])}, follow_redirects=False)
    assert moved.status_code == 303
    assert re.search(r'data-label="Kept in"[^>]*>\s*Company Vault', client.get("/credentials").text)
    sign_in(client, people["mia"])
    refused = client.post(f"/credentials/{credential}/move", data={"csrf_token": csrf(client, "/credentials"),
                                                                   "store": ""}, follow_redirects=False)
    assert refused.status_code == 403


def test_a_refused_move_says_why_in_its_own_open_dialog(world, monkeypatch):
    """Review of 7. 12.: a refused Move… drew the list with the problem at the New credential form's place field, its
    dialog closed: the Move dialog of that credential opens again, the reason at its field."""
    from flowyard.credentials import places
    from flowyard.projects import FieldProblem, Invalid

    client, people, ids, _fake = world
    sign_in(client, people["owner"])
    made = client.post("/credentials", data={
        "csrf_token": csrf(client, "/credentials"), "project": str(ids["finance"]), "whole_project": "on",
        "name": "Pay", "type": "bearer", "production_hosts": "api.example.com", "store": "",
        "production_token": "s3cret-tok"}, follow_redirects=False)
    credential = int(made.headers["location"].split("?")[0].rsplit("/", 1)[1])

    def refuse(*_args, **_kwargs):
        raise Invalid([FieldProblem("store", places.MOVE_REFERENCED)])

    monkeypatch.setattr(places, "move", refuse)
    page = client.post(f"/credentials/{credential}/move", data={"csrf_token": csrf(client, "/credentials"),
                                                                "store": str(ids["store"])}, follow_redirects=False)
    assert page.status_code == 422
    opened = re.search(rf'<dialog [^>]*is-open[^>]*id="(move-{credential})"', page.text)
    assert opened, "the Move dialog is not open"
    dialog = page.text[page.text.index(f'id="move-{credential}"'):]
    dialog = dialog[:dialog.index("</dialog>")]
    assert "It takes a secret its vault already had" in dialog
    new_form = page.text[page.text.index('id="new"'):] if 'id="new"' in page.text else ""
    assert "It takes a secret its vault already had" not in new_form[:new_form.find("</dialog>")]
