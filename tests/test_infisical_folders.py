# SPDX-License-Identifier: AGPL-3.0-or-later
"""Each credential kept in Infisical is a folder of its own (plan 28, Task 2; the owner, 30. 11.: an SSH credential
made four secrets side by side): its secrets named by field, the folder made with its first secret and dropped
with its last, never over or with a secret Flowyard did not make."""
from __future__ import annotations

import pytest

from flowyard.credentials import service
from flowyard.models import Credential
from flowyard.secrets import placing
from tests.test_vault_credentials import BOX, infisical, run_values, world  # noqa: F401 - fixtures

FOLDER = "/flowyard/PAY_FIXEDMARK"


@pytest.fixture(autouse=True)
def fixed_mark(monkeypatch):
    monkeypatch.setattr(placing, "new_mark", lambda: "fixedmark")


def make(database, people, ids, store, name="Pay", **more):
    with database.session() as db:
        return service.create(db, people["mia"], BOX, project_id=ids["finance"], name=name, store_id=store,
                              **({"type": "bearer", "production": {"token": "s3cret-tok"},
                                  "production_hosts": "api.example.com"} | more)).id


def kept(fake, environment="prod"):
    return sorted((path, name) for (env, path, name) in fake.secrets if env == environment)


def test_each_credential_is_one_folder_its_secrets_by_field(world, infisical):  # noqa: F811 - the fixtures of test_vault_credentials
    database, people, ids = world
    fake, store = infisical
    made = make(database, people, ids, store, name="SSH server", type="ssh",
                production={"host": "ssh.example.com", "port": "22", "user": "deploy", "password": "pa55"})
    assert kept(fake) == [("/flowyard/SSH_SERVER_FIXEDMARK", name) for name in ("HOST", "PASSWORD", "PORT", "USER")]
    assert ("prod", "/flowyard") in fake.folders and ("prod", "/flowyard/SSH_SERVER_FIXEDMARK") in fake.folders
    assert run_values(database, people, made, None)["password"] == "pa55"


def test_a_missing_connection_folder_is_made_and_one_there_kept(world, infisical, monkeypatch):  # noqa: F811 - the fixtures of test_vault_credentials
    database, people, ids = world
    fake, store = infisical
    marks = iter(["fixedmark", "othermark"])  # each credential its own mark, as placing.new_mark gives
    monkeypatch.setattr(placing, "new_mark", lambda: next(marks))
    assert ("prod", "/flowyard") not in fake.folders
    make(database, people, ids, store)
    make(database, people, ids, store, name="Pay 2")
    assert kept(fake) == [("/flowyard/PAY_2_OTHERMARK", "TOKEN"), (FOLDER, "TOKEN")]
    assert [line for line in fake.log if line == "POST /api/v2/folders"] == ["POST /api/v2/folders"] * 3


def test_an_old_credential_moves_into_its_folder_at_its_next_save(world, infisical):  # noqa: F811 - the fixtures of test_vault_credentials
    database, people, ids = world
    fake, store = infisical
    made = make(database, people, ids, store)
    comment = fake.secrets[("prod", FOLDER, "TOKEN")]["comment"]
    with database.session() as db:  # as Flowyard kept it before plan 28: beside the others, its name its own
        credential = db.get(Credential, made)
        credential.refs = {**credential.refs, "production": {"token": {"ref": "PAY_TOKEN_FIXEDMARK", "own": True}}}
    fake.secrets.clear()
    fake.put("prod", "/flowyard", "PAY_TOKEN_FIXEDMARK", "old-tok", comment)
    fake.folders.discard(("prod", FOLDER))
    assert run_values(database, people, made, None)["token"] == "old-tok"  # read where it is
    with database.session() as db:
        service.update(db, people["mia"], BOX, made, name="Pay")  # no value typed: it stays where it is
    assert kept(fake) == [("/flowyard", "PAY_TOKEN_FIXEDMARK")]
    with database.session() as db:
        service.update(db, people["mia"], BOX, made, production={"token": "new-tok"})
    assert kept(fake) == [(FOLDER, "TOKEN")]
    assert run_values(database, people, made, None)["token"] == "new-tok"


def test_a_renamed_credential_keeps_its_folder(world, infisical):  # noqa: F811 - the fixtures of test_vault_credentials
    database, people, ids = world
    fake, store = infisical
    made = make(database, people, ids, store)
    with database.session() as db:
        service.update(db, people["mia"], BOX, made, name="Salary", production={"token": "other-tok"})
    assert kept(fake) == [(FOLDER, "TOKEN")]
    assert run_values(database, people, made, None)["token"] == "other-tok"


def test_deleting_drops_the_folder_but_never_a_foreign_secret(world, infisical, monkeypatch):  # noqa: F811 - the fixtures of test_vault_credentials
    database, people, ids = world
    fake, store = infisical
    marks = iter(["fixedmark", "othermark"])
    monkeypatch.setattr(placing, "new_mark", lambda: next(marks))
    made = make(database, people, ids, store)
    other = make(database, people, ids, store, name="Other")
    fake.put("prod", FOLDER, "NOTES", "somebody else's")
    for credential in (made, other):
        with database.session() as db:
            service.delete(db, people["mia"], credential, box=BOX)
    assert kept(fake) == [(FOLDER, "NOTES")]  # theirs stays, and with it the folder
    assert ("prod", FOLDER) in fake.folders and ("prod", "/flowyard/OTHER_OTHERMARK") not in fake.folders


def test_moving_to_another_connection_takes_the_folder(world, infisical):  # noqa: F811 - the fixtures of test_vault_credentials
    database, people, ids = world
    fake, store = infisical
    made = make(database, people, ids, store)
    with database.session() as db:
        service.update(db, people["mia"], BOX, made, store_id=None)  # into Flowyard
    assert kept(fake) == [] and ("prod", FOLDER) not in fake.folders
    assert run_values(database, people, made, None)["token"] == "s3cret-tok"


def test_a_credential_of_references_only_leaves_no_folder(world, infisical):  # noqa: F811 - the fixtures of test_vault_credentials
    """Review of plan 28, I1: a credential whose every field is a secret of the vault has no own secret, so no folder."""
    from flowyard.models import Project
    from flowyard.secrets import keys

    database, people, ids = world
    fake, store = infisical
    with database.session() as db:
        project_key = keys.key_of(db, db.get(Project, ids["finance"]))
    fake.put("prod", "/flowyard/shared", "API", "shared-tok", tags=(project_key,))
    made = make(database, people, ids, store, name="Ref", production={},
                references={"production": {"token": "shared/API"}})
    assert run_values(database, people, made, None)["token"] == "shared-tok"
    assert ("prod", "/flowyard/REF_FIXEDMARK") not in fake.folders
    fake.folders.add(("prod", "/flowyard/REF_FIXEDMARK"))  # as a write that failed after making it left it
    with database.session() as db:
        service.delete(db, people["mia"], made, box=BOX)
    assert ("prod", "/flowyard/REF_FIXEDMARK") not in fake.folders and kept(fake) == [("/flowyard/shared", "API")]


def test_moving_between_two_connections_of_one_project_names_the_folder_by_its_new_mark(world, infisical, monkeypatch):  # noqa: F811
    """Review of plan 28, I2: the folder says whose it is (the mark of the place it is kept now); two connections to
    one project and folder (review of plan 24, I2) never take each other's folder."""
    from flowyard.models import SecretStore
    from flowyard.secrets import connections

    database, people, ids = world
    fake, store = infisical
    marks = iter(["aaaa", "bbbb", "cccc"])
    monkeypatch.setattr(placing, "new_mark", lambda: next(marks))
    with database.session() as db:
        other = connections.create(db, people["owner"], BOX, name="Infisical too", kind="infisical", values={
            "site": db.get(SecretStore, store).settings["site"],
            "project_id": "proj-1", "client_id": "flowyard-id", "client_secret": "flowyard-s3cret"}).id
    made = make(database, people, ids, store)
    assert kept(fake) == [("/flowyard/PAY_AAAA", "TOKEN")]
    for target, folder in ((other, "/flowyard/PAY_BBBB"), (store, "/flowyard/PAY_CCCC")):
        with database.session() as db:
            service.update(db, people["mia"], BOX, made, store_id=target)
        assert kept(fake) == [(folder, "TOKEN")] and {path for _env, path in fake.folders} == {"/flowyard", folder}
        assert run_values(database, people, made, None)["token"] == "s3cret-tok"
