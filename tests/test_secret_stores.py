# SPDX-License-Identifier: AGPL-3.0-or-later
"""Connections to Infisical and Vault and their clients (spec 2026-11-29-flowyard-secret-stores-design.md;
plan 24, Task 2), against the small servers of tests/fakes/vaults.py."""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from flowyard import instance_settings, projects, roles
from flowyard.models import AuditEvent
from flowyard.secret_box import SecretBox
from flowyard.secrets import connections
from flowyard.secrets.base import Secret, StoreFailed, words
from tests._world import build
from tests.fakes import vaults

BOX = SecretBox(Fernet.generate_key().decode())
KEY_PROJECT, KEY_WORKFLOW = "fy-pr-aaaaaaaaaa", "fy-wf-bbbbbbbbbb"


@pytest.fixture
def infisical():
    world = vaults.Infisical()
    server, address = vaults.start(world)
    yield world, address
    server.shutdown()
    server.server_close()


@pytest.fixture
def vault():
    world = vaults.Vault(namespace="team-a")
    server, address = vaults.start(world)
    yield world, address
    server.shutdown()
    server.server_close()


def infisical_values(address, **more):
    return {"site": address, "project_id": "proj-1", "production_environment": "prod", "uat_environment": "staging",
            "folder": "/flowyard", "client_id": "flowyard-id", "client_secret": "flowyard-s3cret", **more}


def vault_values(address, **more):
    return {"address": address, "namespace": "team-a", "mount": "secret", "production_path": "flowyard/production",
            "uat_path": "flowyard/uat", "auth": "approle", "role_id": "role-1", "secret_id": "secret-1", **more}


@pytest.fixture
def people(database):
    found, _ids = build(database)
    return found


def test_an_admin_connects_a_vault_its_secrets_never_shown(database, people, infisical):
    _world, address = infisical
    with database.session() as db:
        made = connections.create(db, people["owner"], BOX, name="Company Infisical", kind="infisical",
                                  values=infisical_values(address))
        shown = connections.view(made)
        assert shown["settings"]["site"] == address and "flowyard-s3cret" not in str(shown)
        assert shown["secrets_set"] == ["client_secret"] and "flowyard-s3cret" not in str(made.settings)
        connections.update(db, people["owner"], BOX, made.id, name="Infisical", values=infisical_values(
            address, client_secret=""))  # left empty: kept
        connections.test(db, people["owner"], BOX, made.id)
        assert db.scalar(select(AuditEvent.action).where(AuditEvent.action == "secret_store.tested"))
        assert instance_settings.http_allowed_hosts(db) == []  # the vault's host is the connection's, not HTTP Request's
    with database.session() as db, pytest.raises(roles.Forbidden):
        connections.create(db, people["mia"], BOX, name="Mine", kind="infisical", values=infisical_values(address))
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        connections.create(db, people["owner"], BOX, name="Infisical", kind="infisical",
                           values=infisical_values("ftp://nowhere", client_id=""))
    assert {(one.field, one.message) for one in refused.value.problems} == {
        ("name", "Another connection has this name."), ("site", "An address starts with http:// or https:// and names a server, such as "
                 "https://vault.example.com:8200."),
        ("client_id", "Fill this in.")}


def test_a_refused_sign_in_is_said_in_words(database, people, infisical, vault):
    _world, address = infisical
    with database.session() as db:
        made = connections.create(db, people["owner"], BOX, name="Wrong", kind="infisical",
                                  values=infisical_values(address, client_secret="nope-s3cret"))
        with pytest.raises(StoreFailed) as failed:
            connections.test(db, people["owner"], BOX, made.id)
        assert failed.value.message == "The vault {name} refused Flowyard's sign-in: {detail}"  # with its words (30. 11.)
        assert failed.value.values["detail"] == "Invalid credentials" and "nope" not in str(failed.value.values)
        quiet = connections.create(db, people["owner"], BOX, name="Nobody", kind="vault",
                                   values=vault_values("http://127.0.0.1:9"))
        with pytest.raises(StoreFailed) as failed:
            connections.test(db, people["owner"], BOX, quiet.id)
        assert words(failed.value, "en") == ("Signing in failed: The vault Nobody did not answer: The request failed: "
                                             "ConnectError: [Errno 111] Connection refused")


def test_infisical_lists_its_folder_with_keys_and_writes_its_own(database, people, infisical):
    world, address = infisical
    world.put("prod", "/flowyard", "DB_PASSWORD", "pa55", tags=(KEY_PROJECT,))
    world.put("prod", "/flowyard/orders", "API_TOKEN", "t0k", comment=f"for orders {KEY_WORKFLOW}")
    world.put("prod", "/flowyard", "META", "m", metadata={"owner": KEY_WORKFLOW})
    world.put("prod", "/elsewhere", "OTHER", "x", tags=(KEY_PROJECT,))
    with database.session() as db:
        client = connections.client(BOX, connections.create(db, people["owner"], BOX, name="I", kind="infisical",
                                                            values=infisical_values(address)))
    found = {one.ref: one.keys for one in client.list("production")}
    assert found == {"DB_PASSWORD": {KEY_PROJECT}, "orders/API_TOKEN": {KEY_WORKFLOW}, "META": {KEY_WORKFLOW}}
    assert client.read("production", "orders/API_TOKEN") == Secret("orders/API_TOKEN", frozenset({KEY_WORKFLOW}), None, "t0k")
    refs = client.put_own("production", "7", "Payments token", {"token": "s3cret"}, {KEY_PROJECT})
    assert refs == {"token": "PAYMENTS_TOKEN_7/TOKEN"}  # a folder of its own (plan 28)
    written = world.secrets[("prod", "/flowyard/PAYMENTS_TOKEN_7", "TOKEN")]
    assert written["value"] == "s3cret" and set(written["comment"].split()) == {"fy-own-7", KEY_PROJECT}
    world.put("prod", "/flowyard/PAYMENTS_TOKEN_8", "TOKEN", "theirs")
    with pytest.raises(StoreFailed) as refused:
        client.put_own("production", "8", "Payments token", {"token": "mine"}, {KEY_PROJECT})
    assert refused.value.message == "A secret {secret} that Flowyard did not make is already in {name}."
    assert world.secrets[("prod", "/flowyard/PAYMENTS_TOKEN_8", "TOKEN")]["value"] == "theirs"
    client.delete_own("production", "7")
    assert ("prod", "/flowyard/PAYMENTS_TOKEN_7", "TOKEN") not in world.secrets and ("prod", "/flowyard", "DB_PASSWORD") in world.secrets
    assert ("prod", "/flowyard/PAYMENTS_TOKEN_7") not in world.folders
    with pytest.raises(StoreFailed) as gone:
        client.read("production", "NOT_THERE")
    assert gone.value.message == "The secret {secret} is no longer in {name}."


def test_infisical_signs_in_again_when_its_token_expires(database, people, infisical):
    world, address = infisical
    world.lifetime = 1
    world.put("staging", "/flowyard", "A", "1", tags=(KEY_PROJECT,))
    with database.session() as db:
        client = connections.client(BOX, connections.create(db, people["owner"], BOX, name="I", kind="infisical",
                                                            values=infisical_values(address)))
    assert [one.ref for one in client.list("uat")] == ["A"]
    import time

    time.sleep(1.2)
    assert [one.ref for one in client.list("uat")] == ["A"]
    assert world.log.count("POST /api/v1/auth/universal-auth/login") == 2


def test_vault_lists_its_paths_with_keys_and_writes_its_own(database, people, vault):
    world, address = vault
    world.put("flowyard/production/orders/db", {"user": "ada", "password": "pa55"}, {"flowyard": KEY_WORKFLOW})
    world.put("flowyard/production/shared", {"token": "t0k"}, {"team": f"{KEY_PROJECT}, other"})
    world.put("elsewhere/x", {"a": "b"}, {"flowyard": KEY_PROJECT})
    with database.session() as db:
        client = connections.client(BOX, connections.create(db, people["owner"], BOX, name="V", kind="vault",
                                                            values=vault_values(address)))
    found = {one.ref: one.keys for one in client.list("production")}
    assert found == {"orders/db#user": {KEY_WORKFLOW}, "orders/db#password": {KEY_WORKFLOW}, "shared#token": {KEY_PROJECT}}
    assert client.read("production", "orders/db#password") == Secret("orders/db#password", frozenset({KEY_WORKFLOW}), None, "pa55")
    assert client.put_own("production", "7", "Db", {"user": "u", "password": "p"}, {KEY_PROJECT}) == {
        "user": "7#user", "password": "7#password"}
    own = world.entries["flowyard/production/7"]
    assert own["data"] == {"user": "u", "password": "p"}
    assert own["custom_metadata"] == {"flowyard": KEY_PROJECT, "flowyard_own": "7"}
    world.put("flowyard/production/8", {"x": "theirs"})
    with pytest.raises(StoreFailed):
        client.put_own("production", "8", "Db", {"x": "mine"}, {KEY_PROJECT})
    client.delete_own("production", "7")
    assert "flowyard/production/7" not in world.entries and "flowyard/production/shared" in world.entries
    assert all(line.endswith("ns=team-a") for line in world.log) and "POST /v1/auth/approle/login ns=team-a" in world.log



def infisical_client(database, people, address):
    with database.session() as db:
        return connections.client(BOX, connections.create(db, people["owner"], BOX, name="I", kind="infisical",
                                                          values=infisical_values(address)))


def vault_client(database, people, address, name="V"):
    with database.session() as db:
        return connections.client(BOX, connections.create(db, people["owner"], BOX, name=name, kind="vault",
                                                          values=vault_values(address)))


def test_a_value_is_read_as_written_never_expanded_from_another_secret(database, people, infisical):
    """Review of plan 24, C1: Infisical expands ${…} by default, with Flowyard's identity, past the keys."""
    world, address = infisical
    world.put("prod", "/flowyard", "OTHER_PROJECT_DB", "theirs", tags=("fy-pr-cccccccccc",))
    world.put("prod", "/flowyard", "MINE", "${OTHER_PROJECT_DB}", tags=(KEY_PROJECT,))
    client = infisical_client(database, people, address)
    assert client.read("production", "MINE") == Secret("MINE", frozenset({KEY_PROJECT}), None, "${OTHER_PROJECT_DB}")


def test_flowyard_s_own_secrets_are_marked_apart_per_placing(database, people, vault, infisical):
    """Review of plan 24, I2: two connections to one vault, or two instances, never take each other's own."""
    world, address = vault
    first, second = vault_client(database, people, address, "V1"), vault_client(database, people, address, "V2")
    first.put_own("production", "m1aaaaaaaaaa", "Db", {"password": "one"}, {KEY_PROJECT})
    second.put_own("production", "m2bbbbbbbbbb", "Db", {"password": "two"}, {KEY_PROJECT})
    first.delete_own("production", "m1aaaaaaaaaa")
    assert [path for path in world.entries] == ["flowyard/production/m2bbbbbbbbbb"]
    world_i, address_i = infisical
    client = infisical_client(database, people, address_i)
    client.put_own("production", "aaaa1", "Mail", {"password": "a"}, {KEY_PROJECT})
    client.put_own("production", "bbbb1", "Mail", {"password": "b"}, {KEY_PROJECT})
    client.put_own("production", "aaaa1", "Mail", {"user": "u"}, {KEY_PROJECT})  # the field password gone: only its own
    assert sorted(f"{path}/{name}" for (_e, path, name) in world_i.secrets) == \
        ["/flowyard/MAIL_AAAA1/USER", "/flowyard/MAIL_BBBB1/PASSWORD"]


def test_vault_marks_before_it_writes_and_says_a_refusal_in_its_own_words(database, people, vault):
    """Review of plan 24, I5 and minor 4."""
    world, address = vault
    client = vault_client(database, people, address)
    world.forbidden.add("metadata POST")
    with pytest.raises(StoreFailed) as refused:
        client.put_own("production", "m3cccccccccc", "Db", {"password": "p"}, {KEY_PROJECT})
    assert refused.value.message == "The vault {name} does not let Flowyard do this: {detail}" and world.entries == {}
    assert "permission denied" in refused.value.values["detail"]
    world.forbidden.clear()
    world.forbidden.add("data POST")
    with pytest.raises(StoreFailed):
        client.put_own("production", "m3cccccccccc", "Db", {"password": "p"}, {KEY_PROJECT})
    assert world.entries == {}  # nothing unmarked or half written left


def test_vault_lists_only_what_a_key_lets_it_and_signs_in_again_only_with_an_old_token(database, people, vault):
    """Review of plan 24, minors 8 and 9: no data read of secrets of other keys; a policy's 403 is no new login."""
    world, address = vault
    for number in range(5):
        world.put(f"flowyard/production/other{number}", {"x": "y"}, {"flowyard": "fy-pr-cccccccccc"})
    world.put("flowyard/production/mine", {"token": "t"}, {"flowyard": KEY_PROJECT})
    client = vault_client(database, people, address)
    world.log.clear()
    assert [one.ref for one in client.list("production", wanted={KEY_PROJECT})] == ["mine#token"]
    assert sum(1 for line in world.log if line.startswith("GET /v1/secret/data/")) == 1
    world.forbidden.add("data GET flowyard/production/mine")
    world.log.clear()
    with pytest.raises(StoreFailed):
        client.read("production", "mine#token")
    assert sum(1 for line in world.log if "approle/login" in line) <= 1


def test_a_connection_s_secret_is_asked_again_when_its_address_changes_and_places_stay_apart(database, people, vault):
    """Review of plan 24, I1, I3 and minor 12."""
    _world, address = vault
    with database.session() as db:
        made = connections.create(db, people["owner"], BOX, name="V", kind="vault", values=vault_values(address))
        with pytest.raises(projects.Invalid) as refused:
            connections.update(db, people["owner"], BOX, made.id, name="V", values=vault_values(
                "http://elsewhere.example.com:8200", secret_id=""))
        assert [(one.field, one.message) for one in refused.value.problems] == [
            ("secret_id", "Type it again: the address changed.")]
        with pytest.raises(projects.Invalid) as same:
            connections.create(db, people["owner"], BOX, name="Same", kind="vault",
                               values=vault_values(address, uat_path="flowyard/production"))
        assert [(one.field, one.message) for one in same.value.problems] == [
            ("uat_path", "Production and UAT need places of their own.")]


def test_a_test_says_which_step_failed_and_the_vault_s_own_words(database, people, infisical, vault):
    """The owner, 30. 11.: without them nobody knows what happened. Test says where it stopped (signing in, reading
    production, reading UAT) and what the vault said, never a secret."""
    _world, address = infisical
    vault_world, vault_address = vault
    with database.session() as db:
        wrong = connections.create(db, people["owner"], BOX, name="Wrong", kind="infisical",
                                   values=infisical_values(address, client_secret="nope-s3cret"))
        with pytest.raises(StoreFailed) as failed:
            connections.test(db, people["owner"], BOX, wrong.id)
        said = words(failed.value, "en")
        assert said == "Signing in failed: The vault Wrong refused Flowyard's sign-in: Invalid credentials"
        assert "nope" not in said
        named = connections.create(db, people["owner"], BOX, name="Named", kind="infisical",
                                   values=infisical_values(address, project_id="My project"))
        with pytest.raises(StoreFailed) as failed:
            connections.test(db, people["owner"], BOX, named.id)
        assert words(failed.value, "en") == ("Reading production (prod, /flowyard) failed: The vault Named answered 404: "
                                             "Project not found")
        vault_world.forbidden.add("metadata GET flowyard/uat")
        made = connections.create(db, people["owner"], BOX, name="Company Vault", kind="vault",
                                  values=vault_values(vault_address))
        with pytest.raises(StoreFailed) as failed:
            connections.test(db, people["owner"], BOX, made.id)
        assert words(failed.value, "en").startswith(
            "Reading UAT (secret/flowyard/uat) failed: The vault Company Vault does not let Flowyard do this: ")
        assert "permission denied" in words(failed.value, "en")
        assert words(failed.value, "cs").startswith("Čtení UAT (secret/flowyard/uat) selhalo: ")


def test_a_value_infisical_hides_is_said_never_sent(database, people, infisical):
    """The owner, 30. 11.: a token from Infisical did not sign in where Postman did. An identity without Read Value
    gets its secrets with their values hidden (secretValueHidden): Flowyard says so instead of sending a stand-in."""
    world, address = infisical
    world.put("prod", "/flowyard", "API_TOKEN", "t0k", tags=(KEY_PROJECT,))
    world.values_hidden = True
    with database.session() as db:
        client = connections.client(BOX, connections.create(db, people["owner"], BOX, name="Hidden", kind="infisical",
                                                            values=infisical_values(address)))
    with pytest.raises(StoreFailed) as hidden:
        client.read("production", "API_TOKEN")
    assert hidden.value.message == ("The vault {name} hides the value of {secret} from Flowyard: let its identity "
                                    "read secret values (Read Value) in the project.")
    assert hidden.value.values == {"name": "Hidden", "secret": "API_TOKEN"}


# --- the audit of 24. 12. 2026 (area A8) ------------------------------------------------------------------------------

def test_an_optional_setting_emptied_on_edit_goes(database, people, vault):
    _world, address = vault
    with database.session() as db:
        made = connections.create(db, people["owner"], BOX, name="V", kind="vault", values=vault_values(address))
        assert made.settings["namespace"] == "team-a"
        connections.update(db, people["owner"], BOX, made.id, name="V", values=vault_values(
            address, namespace="", secret_id="secret-1"))
        assert made.settings["namespace"] == ""
        kept = {name: value for name, value in vault_values(address, secret_id="secret-1").items() if name != "namespace"}
        connections.update(db, people["owner"], BOX, made.id, name="V", values={**kept, "namespace": "team-b"})
        connections.update(db, people["owner"], BOX, made.id, name="V", values=kept)
        assert made.settings["namespace"] == "team-b"  # not named: as it was


@pytest.mark.parametrize("address", ["http://[::1", "https://vault.example.com:99999", "https://vault.example.com:abc",
                                     "vault.example.com", "https://", "https://vault example.com"])
def test_an_address_that_is_none_is_refused(database, people, address):
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        connections.create(db, people["owner"], BOX, name="V", kind="vault", values=vault_values(address))
    assert [one.field for one in refused.value.problems] == ["address"]


def test_a_name_is_taken_in_any_letters(database, people, vault):
    """SQLite's lower() knows ASCII only: a name with an accent twice was a 500, and in other letters let through."""
    _world, address = vault
    with database.session() as db:
        connections.create(db, people["owner"], BOX, name="Šifry", kind="vault", values=vault_values(address))
        for name in ("Šifry", "šifry", "ŠIFRY"):
            with pytest.raises(projects.Invalid) as refused:
                connections.create(db, people["owner"], BOX, name=name, kind="vault", values=vault_values(address))
            assert [one.field for one in refused.value.problems] == ["name"]


def test_new_credentials_do_not_go_to_whatever_comes_after_a_deleted_default(database, people, vault):
    """SQLite gives a deleted connection's number to the next one."""
    _world, address = vault
    with database.session() as db:
        first = connections.create(db, people["owner"], BOX, name="First", kind="vault", values=vault_values(address))
        instance_settings.set_credential_store_policy(db, first.id, locked=True, actor=people["owner"], ip=None)
        connections.delete(db, people["owner"], first.id)
    with database.session() as db:
        connections.create(db, people["owner"], BOX, name="To try", kind="vault", values=vault_values(address))
        assert instance_settings.credential_store_default(db) is None and instance_settings.credential_store_locked(db)


def test_a_test_says_until_when_a_token_lasts(client, monkeypatch):
    from tests._world import build, sign_in

    people, _ids = build(client.app.state.database)
    fake = vaults.Vault(token_left=900, token_whole=1000, token_renews=False)
    server, address = vaults.start(fake)
    with client.app.state.database.session() as db:
        made = connections.create(db, people["owner"], client.app.state.secret_box, name="V", kind="vault",
                                  values={"address": address, "auth": "token", "token": "vault-t0ken"}).id
    sign_in(client, people["owner"])
    page = client.get("/settings?section=secret-stores").text
    import re

    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    tested = client.post(f"/settings/secret-stores/{made}/test", data={"csrf_token": token}).text
    server.shutdown()
    server.server_close()
    assert "It works" in tested and "Its token ends " in tested
