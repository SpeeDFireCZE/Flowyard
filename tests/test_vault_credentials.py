# SPDX-License-Identifier: AGPL-3.0-or-later
"""A credential kept in a vault (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 3): its values
written there with the key of its project or workflow, an existing secret referenced only by its key, read in
a run with the key checked again, moved and deleted with only Flowyard's own secrets."""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from flowyard import projects, workflows
from flowyard.credentials import runtime, service
from flowyard.engine import StepFailed
from flowyard.models import Credential, Project, Workflow
from flowyard.secret_box import SecretBox
from flowyard.secrets import connections, keys
from tests._world import build
from tests.fakes import vaults

BOX = SecretBox(Fernet.generate_key().decode())


@pytest.fixture
def world(database):
    people, ids = build(database)
    with database.session() as db:
        ids["Payments"] = workflows.create(db, people["mia"], name="Payments", project_id=ids["finance"]).id
    return database, people, ids


@pytest.fixture
def vault(world):
    database, people, _ids = world
    fake = vaults.Vault()
    server, address = vaults.start(fake)
    with database.session() as db:
        store = connections.create(db, people["owner"], BOX, name="Vault", kind="vault", values={
            "address": address, "auth": "token", "token": "vault-t0ken"}).id
    yield fake, store
    server.shutdown()
    server.server_close()


@pytest.fixture
def infisical(world):
    database, people, _ids = world
    fake = vaults.Infisical()
    server, address = vaults.start(fake)
    with database.session() as db:
        store = connections.create(db, people["owner"], BOX, name="Infisical", kind="infisical", values={
            "site": address, "project_id": "proj-1", "client_id": "flowyard-id", "client_secret": "flowyard-s3cret"}).id
    yield fake, store
    server.shutdown()
    server.server_close()


def own_entry(fake):
    """The one secret Flowyard made in the fake vault: (its path, its entry)."""
    found = [(path, entry) for path, entry in fake.entries.items() if entry["custom_metadata"].get("flowyard_own")]
    assert len(found) == 1, list(fake.entries)
    return found[0]


def key(db, model, id_):
    return keys.key_of(db, db.get(model, id_))


def make(database, people, ids, store, **more):
    with database.session() as db:
        return service.create(db, people["mia"], BOX, project_id=ids["finance"], name=more.pop("name", "Pay"),
                              type="bearer", production=more.pop("production", {"token": "s3cret-tok"}),
                              production_hosts=more.pop("production_hosts", "api.example.com"), store_id=store, **more).id


def run_values(database, people, credential, workflow, environment="production"):
    with database.session() as db:
        return runtime.reader(db, BOX, people["mia"], environment, credential, workflow)()


def test_typed_values_go_into_the_vault_with_the_project_s_key_never_here(world, vault):
    database, people, ids = world
    fake, store = vault
    made = make(database, people, ids, store)
    with database.session() as db:
        credential, project_key = db.get(Credential, made), key(db, Project, ids["finance"])
        assert credential.production_values is None and credential.store_id == store
        shown = service.view(db, BOX, people["mia"], credential)
        assert shown["set"]["production"] == ["token"] and shown["store"] == "Vault" and "s3cret-tok" not in str(shown)
    path, entry = own_entry(fake)
    assert entry["data"] == {"token": "s3cret-tok"} and path == f"flowyard/production/{entry['custom_metadata']['flowyard_own']}"
    assert entry["custom_metadata"]["flowyard"] == project_key
    values = run_values(database, people, made, ids["Payments"])
    assert values["token"] == "s3cret-tok" and "s3cret-tok" in runtime.secrets_of(values)


def test_a_reference_takes_only_a_secret_of_the_project_or_its_workflow(world, vault):
    database, people, ids = world
    fake, store = vault
    with database.session() as db:
        project_key, payments_key = key(db, Project, ids["finance"]), key(db, Workflow, ids["Payments"])
        other_key = key(db, Project, ids["mia"])
    fake.put("flowyard/production/shared/api", {"token": "shared-tok"}, {"flowyard": project_key})
    fake.put("flowyard/production/payments", {"token": "pay-tok"}, {"flowyard": payments_key})
    fake.put("flowyard/production/notes", {"token": "notes-tok"}, {"flowyard": other_key})
    whole = make(database, people, ids, store, production={}, references={"production": {"token": "shared/api#token"}})
    assert run_values(database, people, whole, ids["Invoices"])["token"] == "shared-tok"
    one = make(database, people, ids, store, name="Pay one", production={}, for_whole_project=False,
               workflow_id=ids["Payments"], references={"production": {"token": "payments#token"}})
    assert run_values(database, people, one, ids["Payments"])["token"] == "pay-tok"
    for ref, scope in (("notes#token", {}), ("payments#token", {})):  # another project's; a workflow's for the project
        with database.session() as db, pytest.raises(projects.Invalid) as refused:
            service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Bad", type="bearer", production_hosts="api.example.com", production={},
                           store_id=store, references={"production": {"token": ref}}, **scope)
        assert [(problem.field, problem.message) for problem in refused.value.problems] == [
            ("production.token", "That secret does not carry the key of this project or workflow.")]
    fake.entries["flowyard/production/shared/api"]["custom_metadata"] = {}  # its key removed in the vault
    from flowyard.secrets import values as kept

    kept._CACHE.clear()  # what was read is kept a minute: then the run reads it again
    with pytest.raises(StepFailed) as stopped:
        run_values(database, people, whole, ids["Invoices"])
    assert stopped.value.message == "The secret {secret} does not belong to this project or workflow."


def test_moving_and_deleting_take_care_of_flowyard_s_own_secrets_only(world, vault):
    database, people, ids = world
    fake, store = vault
    made = make(database, people, ids, None)  # in Flowyard
    with database.session() as db:
        service.update(db, people["mia"], BOX, made, store_id=store)
        assert db.get(Credential, made).production_values is None
    assert own_entry(fake)[1]["data"] == {"token": "s3cret-tok"}
    with database.session() as db:
        service.update(db, people["mia"], BOX, made, store_id=None)  # back into Flowyard
    assert fake.entries == {}
    assert run_values(database, people, made, ids["Invoices"])["token"] == "s3cret-tok"
    with database.session() as db:
        project_key = key(db, Project, ids["finance"])
    fake.put("flowyard/production/kept", {"token": "theirs"}, {"flowyard": project_key})
    referenced = make(database, people, ids, store, name="Ref", production={}, references={"production": {"token": "kept#token"}})
    with database.session() as db:
        service.delete(db, people["mia"], referenced, box=BOX)
    assert "flowyard/production/kept" in fake.entries  # only referenced: never deleted
    own = make(database, people, ids, store, name="Own")
    fake.token = "changed"  # the vault refuses Flowyard now
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        service.delete(db, people["mia"], own, box=BOX)
    assert refused.value.problems[0].message == "The vault {name} refused Flowyard's sign-in: {detail}"
    with database.session() as db:
        assert db.get(Credential, own) is not None


def test_a_name_a_foreign_secret_has_is_refused_and_the_credential_stays(world, infisical, monkeypatch):
    database, people, ids = world
    fake, store = infisical
    made = make(database, people, ids, None, name="Payments token")
    from flowyard.secrets import placing

    monkeypatch.setattr(placing, "new_mark", lambda: "fixedmark")  # the name its secret would get
    fake.put("prod", "/flowyard/PAYMENTS_TOKEN_FIXEDMARK", "TOKEN", "someone else's")  # its folder (plan 28)
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        service.update(db, people["mia"], BOX, made, store_id=store)
    assert refused.value.problems[0].message == "A secret {secret} that Flowyard did not make is already in {name}."
    assert fake.secrets[("prod", "/flowyard/PAYMENTS_TOKEN_FIXEDMARK", "TOKEN")]["value"] == "someone else's"
    with database.session() as db:
        assert db.get(Credential, made).store_id is None


def test_changing_its_workflow_rekeys_its_own_secrets_and_a_used_connection_stays(world, vault):
    database, people, ids = world
    fake, store = vault
    made = make(database, people, ids, store)
    with database.session() as db:
        service.update(db, people["mia"], BOX, made, for_whole_project=False, workflow_id=ids["Payments"])
        payments_key = key(db, Workflow, ids["Payments"])
    assert own_entry(fake)[1]["custom_metadata"]["flowyard"] == payments_key
    with pytest.raises(StepFailed):  # one workflow's now: refused in another
        run_values(database, people, made, ids["Invoices"])
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        connections.delete(db, people["owner"], store)
    assert refused.value.problems[0].message == "Credentials keep their values here: {names}."


def test_moving_between_two_connections_to_one_vault_keeps_the_values(world, vault):
    """Review of plan 24, I2: each placing has its own mark; the old one's removal never takes the new one's."""
    database, people, ids = world
    fake, store = vault
    with database.session() as db:
        second = connections.create(db, people["owner"], BOX, name="Same vault", kind="vault", values={
            "address": f"http://127.0.0.1:{_port(fake, db, store)}", "auth": "token", "token": "vault-t0ken"}).id
    made = make(database, people, ids, store)
    with database.session() as db:
        service.update(db, people["mia"], BOX, made, store_id=second)
    assert run_values(database, people, made, ids["Invoices"])["token"] == "s3cret-tok"
    assert len(fake.entries) == 1


def _port(fake, db, store):
    from flowyard.models import SecretStore

    return db.get(SecretStore, store).settings["address"].rsplit(":", 1)[1]


def test_a_project_purged_takes_its_credentials_secrets_and_a_moved_workflow_its_own(world, vault, client_free=None):
    """Review of plan 24, I4 and I6."""
    database, people, ids = world
    fake, store = vault
    from flowyard import projects as projects_
    from flowyard import trash

    with database.session() as db:
        team = projects_.create_team(db, people["owner"], name="Gone soon", color="#7db2ff", description="")
        gone_project = team.id
    with database.session() as db:
        doomed = service.create(db, people["owner"], BOX, project_id=gone_project, name="Doomed", type="bearer", production_hosts="api.example.com",
                                production={"token": "t"}, store_id=store).id
    assert any(entry["custom_metadata"].get("flowyard_own") for entry in fake.entries.values())
    with database.session() as db:
        projects_.delete(db, people["owner"], gone_project)
    with database.session() as db:
        trash.purge(db, people["owner"], "project", gone_project, box=BOX)
    with database.session() as db:
        assert db.get(Credential, doomed) is None
    assert fake.entries == {}
    one = make(database, people, ids, store, name="Moving", for_whole_project=False, workflow_id=ids["Payments"])
    with database.session() as db:
        workflows.move(db, people["mia"], ids["Payments"], ids["mia"])
    with database.session() as db:
        moved = db.get(Credential, one)
        assert moved.project_id == ids["mia"] and moved.workflow_id == ids["Payments"]
    assert run_values(database, people, one, ids["Payments"])["token"] == "s3cret-tok"


def test_a_scope_that_a_referenced_secret_lacks_is_refused(world, vault):
    """Review of plan 24, I7."""
    database, people, ids = world
    fake, store = vault
    with database.session() as db:
        payments_key = key(db, Workflow, ids["Payments"])
    fake.put("flowyard/production/payments", {"token": "pay-tok"}, {"flowyard": payments_key})
    one = make(database, people, ids, store, name="Pay one", production={}, for_whole_project=False,
               workflow_id=ids["Payments"], references={"production": {"token": "payments#token"}})
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        service.update(db, people["mia"], BOX, one, for_whole_project=True)
    assert [(problem.field, problem.message) for problem in refused.value.problems] == [
        ("production.token", "That secret does not carry the key of this project or workflow.")]


def test_a_vault_that_is_down_lets_a_name_change_and_a_deletion_said(world, vault, monkeypatch):
    """Review of plan 24, minors 3, 5 and 10."""
    database, people, ids = world
    fake, store = vault
    made = make(database, people, ids, store)
    fake.token = "changed"  # the vault refuses Flowyard now
    with database.session() as db:
        service.update(db, people["mia"], BOX, made, name="Renamed", production={"token": ""})
        assert db.get(Credential, made).name == "Renamed"
    with database.session() as db:
        service.delete(db, people["mia"], made, box=BOX, even_if_vault_fails=True)
    from sqlalchemy import select

    from flowyard.models import AuditEvent

    with database.session() as db:
        said = [(event.action, event.details) for event in db.scalars(select(AuditEvent).where(
            AuditEvent.target_type == "credential", AuditEvent.target_id == str(made)).order_by(AuditEvent.id))]
    assert [action for action, _details in said] == ["credential.created", "credential.values_in_vault",
                                                     "credential.updated", "credential.deleted",
                                                     "credential.left_in_vault"]
    assert said[1][1]["names"] and "s3cret" not in str(said)


def test_a_save_says_when_a_step_names_another_workflow_s_credential(world, vault):
    """Review of plan 24, minor 15."""
    from flowyard import definitions as definitions_
    from flowyard import workflow_versions
    from tests._engine import definition, edge, node

    database, people, ids = world
    _fake, store = vault
    one = make(database, people, ids, None, name="Invoices only", for_whole_project=False, workflow_id=ids["Invoices"])
    step = dict(node("h", "httpRequest", "Ask", {"method": "GET", "url": "https://api.example.com"}, 200),
                credentials={"auth": one})
    flow = definition([node("m", "manualTrigger", "Start"), step], [edge("m", "h")])
    with database.session() as db, pytest.raises(workflow_versions.DefinitionRefused) as refused:
        workflow_versions.save(db, people["mia"], ids["Payments"], target="uat", base_version=1, definition=flow)
    assert [(problem.node_id, problem.message) for problem in refused.value.problems] == [
        ("h", "This credential belongs to another workflow.")]
    assert definitions_ is not None


def test_what_a_run_read_is_forgotten_after_its_minute(monkeypatch):
    """Review of plan 24, minor 2: expired values left the memory only past 10 000 entries."""
    from flowyard.secrets import values as kept
    from flowyard.secrets.base import Secret

    secret = Secret("new", frozenset(), None, "new-value")
    monkeypatch.setattr(kept, "_CACHE", {("old",): (secret, 0.0)})  # long expired
    kept._remember(("new",), secret)
    assert list(kept._CACHE) == [("new",)] and kept._kept(("new",)) == secret and kept._kept(("old",)) is None
