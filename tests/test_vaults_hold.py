# SPDX-License-Identifier: AGPL-3.0-or-later
"""Credentials kept in a vault (audit of 24. 12. 2026, area A8): nobody takes another's value through it, no value is lost
on its way there, out of it or in a change, and a vault that is slow, silent or odd stops neither the database nor
anybody else."""
from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from flowyard import projects, trash, workflows
from flowyard.credentials import cleanup, keeping, places, runtime, service
from flowyard.engine import StepFailed
from flowyard.models import AuditEvent, Credential, Project, Workflow, utcnow
from flowyard.secret_box import SecretBox
from flowyard.secrets import base, connections, keys, values as kept
from tests._speed import slower
from tests._world import API, Beside, build, set_role, sign_in
from tests.fakes import vaults

BOX = SecretBox(Fernet.generate_key().decode())


class World:
    """The people, a fake vault and a connection to it."""

    def __init__(self, database, box, fake) -> None:
        self.database, self.box, self.fake = database, box, fake
        self.people, self.ids = build(database)
        self.server, self.address = vaults.start(fake)
        with database.session() as db:
            self.ids["Payments"] = workflows.create(db, self.people["mia"], name="Payments",
                                                    project_id=self.ids["finance"]).id
        given = {"address": self.address, "auth": "token", "token": "vault-t0ken"} if isinstance(fake, vaults.Vault) else {
            "site": self.address, "project_id": "proj-1", "client_id": "flowyard-id", "client_secret": "flowyard-s3cret"}
        with database.session() as db:
            self.store = connections.create(db, self.people["owner"], box, name="Store", values=given, kind="vault"
                                            if isinstance(fake, vaults.Vault) else "infisical").id

    def make(self, name="Pay", store=True, **more) -> int:
        fields = {"type": "bearer", "production": {"token": "s3cret-tok"}, "production_hosts": "api.example.com", **more}
        with self.database.session() as db:
            return service.create(db, self.people["mia"], self.box, project_id=self.ids["finance"], name=name,
                                  store_id=self.store if store else None, **fields).id

    def change(self, credential: int, who="mia", **more) -> Credential:
        with self.database.session() as db:
            return service.update(db, self.people[who], self.box, credential, **more)

    def read(self, credential: int, workflow="Payments", environment="production") -> dict:
        with self.database.session() as db:
            found = runtime.reader(db, self.box, self.people["mia"], environment, credential, self.ids[workflow])
        return dict(found())

    def key(self, model, name) -> str:
        with self.database.session() as db:
            return keys.key_of(db, db.get(model, self.ids[name]))

    def stored(self) -> dict[str, dict]:
        """What the vault holds: by the place of each secret its values."""
        if isinstance(self.fake, vaults.Vault):
            return {path: one["data"] for path, one in self.fake.entries.items()}
        found: dict[str, dict] = {}
        for (environment, path, name), one in self.fake.secrets.items():
            found.setdefault(f"{environment}{path}", {})[name] = one["value"]
        return found

    def said(self, credential: int) -> list[str]:
        with self.database.session() as db:
            return list(db.scalars(select(AuditEvent.action).where(
                AuditEvent.target_type == "credential", AuditEvent.target_id == str(credential)).order_by(AuditEvent.id)))


@pytest.fixture(autouse=True)
def nothing_remembered(monkeypatch):
    monkeypatch.setattr(kept, "_CACHE", {})
    monkeypatch.setattr(base, "_silent", {})


@pytest.fixture(params=["vault", "infisical"])
def world(database, request):
    found = World(database, BOX, vaults.Vault() if request.param == "vault" else vaults.Infisical())
    yield found
    found.server.shutdown()
    found.server.server_close()


@pytest.fixture
def vault(database):
    found = World(database, BOX, vaults.Vault())
    yield found
    found.server.shutdown()
    found.server.server_close()


def problems(refused) -> list[tuple[str | None, str]]:
    return [(one.field, one.message) for one in refused.value.problems]


# --- whose secret it is -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["vault", "infisical"])
def test_another_credential_s_own_secret_is_neither_offered_nor_taken(client, kind):
    """An editor uses the bank's token only on the bank's hosts. The vault offered its secret for a credential of their
    own, which sent it to theirs."""
    world = World(client.app.state.database, client.app.state.secret_box,
                  vaults.Vault() if kind == "vault" else vaults.Infisical())
    try:
        world.make("Bank", production={"token": "the-bank-s3cret"})
        if kind == "vault":
            world.fake.put("flowyard/production/shared", {"token": "for everybody"}, {"flowyard": world.key(Project, "finance")})
            own, shared = next(path for path in world.fake.entries if "shared" not in path), "shared#token"
            own = f"{own.rpartition('/')[2]}#token"
        else:
            world.fake.put("prod", "/flowyard", "SHARED", "for everybody", tags=(world.key(Project, "finance"),))
            own, shared = f"{next(path for _env, path, name in world.fake.secrets if name == 'TOKEN')}/TOKEN"[10:], "SHARED"
        set_role(world.database, world.ids["finance"], world.people["otto"], "editor")
        sign_in(client, world.people["otto"])
        offered = client.get(f"/credentials/secrets?store={world.store}&project={world.ids['finance']}").json()
        assert offered == {"production": [shared], "uat": []}

        def ask(ref):
            return client.post("/api/v1/credentials", headers=API, json={
                "project": world.ids["finance"], "name": "Mine", "type": "bearer", "store": world.store, "production": {},
                "references": {"production": {"token": ref}}, "production_hosts": "otto.example.com"})

        refused = ask(own)
        assert refused.status_code == 422 and refused.json()["problems"][0]["field"] == "production.token"
        assert ask(shared).status_code == 201
    finally:
        world.server.shutdown()
        world.server.server_close()


def test_a_credential_that_takes_another_s_secret_already_stops(vault):
    bank = vault.make("Bank")
    mine = vault.make("Mine")
    with vault.database.session() as db:
        taken = dict(db.get(Credential, bank).refs["production"]["token"], own=False)
        db.get(Credential, mine).refs = {"production": {"token": taken}}
    with pytest.raises(StepFailed) as stopped:
        vault.read(mine)
    assert stopped.value.message == kept.ANOTHERS and vault.read(bank) == {"token": "s3cret-tok"}


@pytest.mark.parametrize("kind", ["anthropic", "jira_cloud"])
def test_every_secret_value_may_come_from_a_vault(vault, kind):
    given = {"anthropic": ({}, "api_key"), "jira_cloud": ({"site": "https://acme.atlassian.net", "email": "a@example.com"},
                                                          "api_token")}[kind]
    vault.fake.put("flowyard/production/shared", {"key": "k-from-the-vault"}, {"flowyard": vault.key(Project, "finance")})
    made = vault.make(type=kind, production=given[0], production_hosts="",
                      references={"production": {given[1]: "shared#key"}})
    assert vault.read(made)[given[1]] == "k-from-the-vault"


# --- nothing is lost --------------------------------------------------------------------------------------------------

def _name_taken_meanwhile(world, name):
    """While the vault is written, somebody else makes a credential of the name: the database refuses the change."""
    taken = []

    def asked(line):
        if not taken and line.split(" ")[0] in ("POST", "PATCH") and "login" not in line:
            taken.append(line)
            world.make(name, store=False)

    world.fake.asked = asked


def test_a_move_the_database_refuses_loses_nothing(world):
    """The old place was emptied before the change was committed: a commit that failed lost the values for good."""
    made = world.make(uat={"token": "uat-tok"}, uat_hosts="uat.example.com")
    before = world.stored()
    with world.database.session() as db:
        original = db.commit
        turns = iter([original, original])  # the first lets go of the database, the second is the change

        def commit():
            step = next(turns, None)
            if step is None:
                raise RuntimeError("the database went away")
            step()

        db.commit = commit
        with pytest.raises(RuntimeError):
            service.update(db, world.people["mia"], world.box, made, store_id=None)
        db.commit = original
        db.rollback()
    assert world.stored() == before and world.read(made) == {"token": "s3cret-tok"}


def test_what_the_database_does_not_take_is_put_back_in_the_vault(world):
    made = world.make(production={"token": "first"})
    before = world.stored()
    _name_taken_meanwhile(world, "Taken")
    with pytest.raises(projects.Invalid) as refused:
        world.change(made, name="Taken", production={"token": "second"})
    assert problems(refused) == [("name", "Another credential of the project has this name.")]
    assert world.stored() == before and world.read(made) == {"token": "first"}
    _name_taken_meanwhile(world, "Another")
    with pytest.raises(projects.Invalid):
        world.make("Another")
    assert world.stored() == before  # and a new credential leaves nothing behind


@pytest.mark.parametrize("act", ["moved", "made", "both environments"])
def test_a_commit_whose_answer_was_lost_takes_nothing_out_of_the_vault(world, monkeypatch, act):
    """The database had the credential in the vault and its values here gone, and what looked like a failed save deleted
    them there: they were nowhere."""
    made = world.make("Kept here", store=False) if act == "moved" else None
    real = Session.commit

    def commit(self):
        real(self)
        if world.stored():
            monkeypatch.setattr(Session, "commit", real)
            raise OperationalError("COMMIT", {}, Exception("server closed the connection unexpectedly"))

    monkeypatch.setattr(Session, "commit", commit)
    with pytest.raises(OperationalError):
        if act == "moved":
            world.change(made, store_id=world.store)
        else:
            world.make("New", **({"uat": {"token": "uat-tok"}, "uat_hosts": "u.example.com"} if act == "both environments" else {}))
    with world.database.session() as db:
        made = made or db.scalar(select(Credential.id))
        assert db.get(Credential, made).store_id == world.store
    assert world.read(made) == {"token": "s3cret-tok"}


def _meanwhile(world, work) -> Beside:
    """`work` of somebody else, begun as the vault is written to."""
    other = Beside(work)

    def asked(line):
        if other.ident is None and line.split(" ")[0] in ("POST", "PATCH") and "login" not in line:
            other.start()
            other.join(0.5)

    world.fake.asked = asked
    return other


@pytest.mark.parametrize("change", ["value", "hosts"])
def test_what_is_saved_while_a_credential_moves_into_a_vault_stays(world, change):
    """The page said "saved", and the move wrote the old token over the new one, and allowed the host taken off again."""
    made = world.make(store=False, production_hosts="only.example\nb.example")
    new = {"production": {"token": "t1"}} if change == "value" else {"production_hosts": "only.example"}
    other = _meanwhile(world, lambda: world.change(made, **new))
    world.change(made, store_id=world.store)
    assert other.end() is None
    with world.database.session() as db:
        found = db.get(Credential, made)
        assert found.store_id == world.store and (change == "value" or found.production_hosts == "only.example")
    assert world.read(made) == {"token": "t1" if change == "value" else "s3cret-tok"}


def test_a_change_of_another_server_meanwhile_is_not_written_over(world):
    """One waits for the other in one process; of two servers on one database the later says so."""
    made = world.make(store=False, production_hosts="only.example\nb.example")

    def elsewhere():
        with world.database.session() as db:
            found = db.get(Credential, made)
            found.production_hosts, found.updated_at = "only.example", found.updated_at + timedelta(seconds=1)

    other = _meanwhile(world, elsewhere)
    with pytest.raises(projects.Invalid) as refused:
        world.change(made, store_id=world.store)
    assert other.end() is None and problems(refused) == [("store", keeping.BUSY)] and world.stored() == {}
    with world.database.session() as db:
        found = db.get(Credential, made)
        assert (found.store_id, found.production_hosts) == (None, "only.example")
    world.fake.asked = None
    world.change(made, store_id=world.store)
    assert world.read(made) == {"token": "s3cret-tok"}


def test_an_empty_secret_of_1_2_2_goes_with_its_credential(vault):
    """It made one beside a secret that was there already; named by nobody, it was passed over."""
    vault.fake.put("flowyard/production/shared", {"token": "theirs"}, {"flowyard": vault.key(Project, "finance")})
    made = vault.make(production={}, references={"production": {"token": "shared#token"}})
    vault.fake.put("flowyard/production/mark1", {}, {"flowyard": vault.key(Project, "finance"), "flowyard_own": "mark1"})
    with vault.database.session() as db:
        found = db.get(Credential, made)
        found.refs = {**found.refs, "_mark": "mark1"}  # as it was then: one for both environments
    with vault.database.session() as db:
        service.delete(db, vault.people["mia"], made, box=vault.box)
    assert set(vault.stored()) == {"flowyard/production/shared"} and "credential.vault_secrets_deleted" not in vault.said(made)


@pytest.mark.parametrize("act", ["made", "moved"])
def test_a_connection_deleted_while_the_first_credential_is_written_into_it(world, act):
    made = world.make("Kept here", store=False) if act == "moved" else None

    def deleted():
        with world.database.session() as db:
            connections.delete(db, world.people["owner"], world.store)

    other = _meanwhile(world, deleted)
    with pytest.raises(projects.Invalid) as refused:
        world.change(made, store_id=world.store) if act == "moved" else world.make("New")
    assert other.end() is None and problems(refused) == [("store", service.NO_SUCH_STORE)] and world.stored() == {}
    if act == "moved":
        assert world.read(made) == {"token": "s3cret-tok"}


def test_a_connection_deleted_while_a_credential_is_being_kept_there_stays(vault):
    """The deletion had looked who uses it before the other was there, and met the foreign key: "something went wrong"."""
    def deleted():
        with vault.database.session() as db:
            connections.delete(db, vault.people["owner"], vault.store)

    other = Beside(deleted)
    with vault.database.session() as db:
        db.add(Credential(project_id=vault.ids["finance"], name="Bank", name_key="bank", type="bearer", store_id=vault.store,
                          created_by=vault.people["mia"].id, production_hosts="a.example"))
        db.flush()
        other.start()
        other.join(0.5)
    error = other.end()
    assert isinstance(error, projects.Invalid) and [one.message for one in error.problems] == [connections.IN_USE]
    with vault.database.session() as db:
        assert connections.get(db, vault.store)


@pytest.mark.parametrize("moment", ["before", "during"])
def test_what_is_restored_while_the_trash_is_emptied_is_whole_or_gone(vault, monkeypatch, moment):
    """The workflow was back, and what its credential kept in the vault was deleted all the same; on PostgreSQL a moment
    later the credential itself went, too."""
    made = vault.make(for_whole_project=False, workflow_id=vault.ids["Payments"])
    with vault.database.session() as db:
        workflows.delete(db, vault.people["mia"], vault.ids["Payments"])
    with vault.database.session() as db:
        db.get(Workflow, vault.ids["Payments"]).deleted_at = utcnow() - timedelta(days=60)

    def restore():
        with vault.database.session() as db:
            trash.restore(db, vault.people["owner"], "workflow", vault.ids["Payments"])

    where, name = (trash, "_purge") if moment == "before" else (cleanup, "forget")
    real, other = getattr(where, name), Beside(restore)

    def meanwhile(*given):
        other.start()
        other.join(1)
        return real(*given)

    monkeypatch.setattr(where, name, meanwhile)
    assert trash.empty(vault.database, None, vault.box) == ((0, []) if moment == "before" else (1, []))
    assert other.end() is None if moment == "before" else isinstance(other.end(), projects.NotFound)
    with vault.database.session() as db:
        there = [db.get(Workflow, vault.ids["Payments"]) is not None, db.get(Credential, made) is not None, vault.stored() != {}]
        assert there == [moment == "before"] * 3
    if moment == "before":
        assert vault.read(made) == {"token": "s3cret-tok"}


def test_a_change_the_vault_refuses_half_way_is_taken_back(database, caplog):
    """The new user stayed with the old password, and the runs signed in with the two at once."""
    world = World(database, BOX, vaults.Infisical())
    made = world.make(type="basic", production={"user": "old-user", "password": "old-password"})
    written = []

    def asked(line):
        if line.startswith("PATCH"):
            written.append(line)
            if len(written) == 2:
                return 500, {"message": "out of order"}
        return None

    world.fake.asked = asked
    with pytest.raises(projects.Invalid) as refused:
        world.change(made, production={"user": "new-user", "password": "new-password"})
    assert problems(refused) == [("store", base.SAID)]
    assert world.read(made) == {"user": "old-user", "password": "old-password"}
    world.fake.asked = lambda line: (500, {"message": "down"}) if line.startswith("PATCH") and "PASSWORD" in line else None
    with pytest.raises(projects.Invalid) as refused:  # nor can it be taken back: that is said
        world.change(made, production={"user": "new-user", "password": "new-password"})
    assert "write them again" in refused.value.problems[0].message
    (line,) = [one.getMessage() for one in caplog.records if "could not be taken back" in one.getMessage()]
    assert "500" in line and "{" not in line  # the vault's own words, filled in
    world.server.shutdown()
    world.server.server_close()


def test_a_deletion_the_vault_refuses_half_way_has_deleted_nothing(vault):
    made = vault.make(uat={"token": "uat-tok"}, uat_hosts="uat.example.com")
    before = vault.stored()
    vault.fake.asked = lambda line: (403, {"errors": ["permission denied"]}) if "/metadata/flowyard/uat/" in line else None
    with vault.database.session() as db, pytest.raises(projects.Invalid) as refused:
        service.delete(db, vault.people["mia"], made, box=vault.box)
    assert problems(refused) == [("store", base.DENIED_SAYING)] and vault.stored() == before
    assert vault.read(made) == {"token": "s3cret-tok"}


def test_a_purge_empties_the_vault_only_once_it_is_done(vault):
    made = vault.make(for_whole_project=False, workflow_id=vault.ids["Payments"])
    with vault.database.session() as db:
        workflows.delete(db, vault.people["mia"], vault.ids["Payments"])
    held = []
    vault.fake.asked = lambda line: held.append(_there(vault, made)) if line.startswith("DELETE") else None
    with vault.database.session() as db:
        trash.purge(db, vault.people["owner"], "workflow", vault.ids["Payments"], box=vault.box)
    assert held == [False] and vault.stored() == {}
    assert vault.said(made)[-2:] == ["credential.deleted", "credential.vault_secrets_deleted"]


def _there(world, credential) -> bool:
    with world.database.session() as db:
        return db.get(Credential, credential) is not None


def test_out_of_a_vault_that_does_not_answer_nothing_is_dropped_without_a_word(vault):
    made = vault.make(uat={"token": "uat-tok"}, uat_hosts="uat.example.com")
    vault.fake.asked = lambda _line: (503, {"errors": ["Vault is sealed"]})
    with pytest.raises(projects.Invalid) as refused:
        vault.change(made, store_id=None, production={"token": "typed-anew"})
    assert problems(refused) == [("store", base.SAID), ("uat.token", "Fill this in.")]
    with vault.database.session() as db, pytest.raises(projects.Invalid) as refused:  # an admin's move has no fields
        places.move(db, vault.people["owner"], vault.box, made, None)
    assert problems(refused) == [("store", base.SAID)]
    moved = vault.change(made, store_id=None, production={"token": "typed-anew"}, uat={"token": "uat-anew"})
    assert moved.left_in_vault == "Store" and vault.read(made, environment="uat") == {"token": "uat-anew"}
    second = vault.make("Second", store=False)
    vault.fake.asked = None
    vault.change(second, store_id=vault.store)
    vault.fake.asked = lambda _line: (503, {"errors": ["Vault is sealed"]})
    vault.change(second, store_id=None, production={"token": "only this one"}, clear_uat=True)
    assert vault.read(second) == {"token": "only this one"}


def test_uat_values_written_again_get_a_name_of_their_own(vault):
    """Azure keeps the name of a deleted secret for ninety days."""
    made = vault.make(uat={"token": "one"}, uat_hosts="uat.example.com")
    first = {path for path in vault.stored() if "/uat/" in path}
    vault.change(made, clear_uat=True)
    assert not [path for path in vault.stored() if "/uat/" in path]
    vault.change(made, uat={"token": "two"})
    again = {path for path in vault.stored() if "/uat/" in path}
    assert len(again) == 1 and not again & first and vault.read(made, environment="uat") == {"token": "two"}


# --- a vault takes its time -------------------------------------------------------------------------------------------

def test_nothing_of_the_database_is_held_while_a_vault_is_asked(client):
    """Each question held a connection of the pool, and on SQLite the one write lock: a slow vault stopped everybody."""
    from flowyard.notifications import events

    world = World(client.app.state.database, client.app.state.secret_box, vaults.Vault())
    held: dict[str, int] = {}
    doing = ["making"]

    def asked(_line):
        held[doing[0]] = max(held.get(doing[0], 0), world.database.engine.pool.checkedout())
        with world.database.session() as db:  # and somebody else writes
            db.get(Project, world.ids["mia"]).description = f"{len(held)} {time.monotonic()}"

    def act(name, work):
        events.flush()  # that the vault works is written in a thread of its own
        doing[0] = name
        return work()

    world.fake.asked = asked
    try:
        made = world.make()
        act("a change", lambda: world.change(made, name="Renamed", production={"token": "two"}))
        act("its scope", lambda: world.change(made, for_whole_project=False, workflow_id=world.ids["Payments"]))
        act("a run's reading", lambda: world.read(made))
        act("moving out", lambda: world.change(made, store_id=None))
        act("moving in", lambda: world.change(made, store_id=world.store))
        with world.database.session() as db:
            act("deleting", lambda: service.delete(db, world.people["mia"], made, box=world.box))
        with world.database.session() as db:
            act("a test", lambda: connections.test(db, world.people["owner"], world.box, world.store))
        sign_in(client, world.people["mia"])
        act("the list", lambda: client.get(f"/credentials/secrets?store={world.store}&project={world.ids['finance']}"))
    finally:
        world.server.shutdown()
        world.server.server_close()
    assert held == dict.fromkeys(["making", "a change", "its scope", "a run's reading", "moving out", "moving in",
                                  "deleting", "a test", "the list"], 0)


def test_two_changes_at_once_lose_neither(vault):
    """Each reads the secret and writes it whole: the second would write back what the first changed."""
    made = vault.make(type="basic", production={"user": "u1", "password": "p1"})
    second = threading.Thread(target=lambda: vault.change(made, production={"password": "p2"}))

    def asked(line):
        if line.startswith("POST /v1/secret/data/") and second.ident is None:
            second.start()
            time.sleep(0.3)

    vault.fake.asked = asked
    vault.change(made, production={"user": "u2"})
    second.join(20)
    assert vault.read(made) == {"user": "u2", "password": "p2"}


def test_a_vault_that_kept_us_waiting_is_not_asked_again_at_once(vault, monkeypatch):
    made = vault.make()
    monkeypatch.setattr(base, "TIMEOUT", 1)
    asked = []

    def slow(line):
        asked.append(line)
        time.sleep(1.5)

    vault.fake.asked = slow
    for _run in range(3):
        with pytest.raises(StepFailed) as failed:
            vault.read(made)
        assert failed.value.message == base.DID_NOT_ANSWER
    assert len(asked) == 1 and "did not answer a moment ago" in failed.value.words()
    vault.fake.asked = None
    base.ask_again()
    assert vault.read(made) == {"token": "s3cret-tok"}


def test_a_stranger_does_not_wait_for_what_somebody_else_asks(vault):
    """A thread of the server for each call of a webhook, for as long as its vault is silent."""
    made = vault.make()
    vault.fake.asked = lambda _line: time.sleep(2)
    first = threading.Thread(target=lambda: vault.read(made))
    first.start()
    time.sleep(0.5)
    with vault.database.session() as db:
        read = runtime.reader(db, vault.box, vault.people["mia"], "production", made, vault.ids["Payments"], patience=0.7)
    began = time.monotonic()
    with pytest.raises(StepFailed) as failed:
        read()
    assert failed.value.message == base.DID_NOT_ANSWER and time.monotonic() - began < 1.5 * slower()
    first.join(20)
    assert read() == {"token": "s3cret-tok"}  # what the first one read is there for all


# --- how much is asked, and what is odd -------------------------------------------------------------------------------

def test_a_save_reads_no_secret_of_others(vault):
    for number in range(40):
        vault.fake.put(f"flowyard/production/other{number}", {"x": "y"}, {"flowyard": vault.key(Project, "finance")})
        vault.fake.put(f"flowyard/uat/other{number}", {"x": "y"}, {"flowyard": vault.key(Project, "finance")})
    vault.fake.log.clear()
    made = vault.make(type="basic", production={"user": "u", "password": "p"})
    vault.change(made, production={"password": "p2"})
    vault.read(made)
    with vault.database.session() as db:
        service.delete(db, vault.people["mia"], made, box=vault.box)
    assert not [line for line in vault.fake.log if "other" in line or "?list" in line]
    assert len(vault.fake.log) < 25, vault.fake.log


def test_only_what_changed_is_written(vault):
    mail = {"host": "smtp.example.com", "port": "", "security": "starttls", "user": "u", "password": "p", "from": "a@example.com"}
    made = vault.make(type="smtp", production=mail, uat=mail, production_hosts="")
    vault.fake.log.clear()
    vault.change(made, uat={"password": "p2"})
    written = [line for line in vault.fake.log if line.startswith("POST") and "/data/" in line]
    assert len(written) == 1 and "/uat/" in written[0]
    with vault.database.session() as db:
        details = db.scalars(select(AuditEvent.details).where(AuditEvent.action == "credential.updated")).all()
    assert details == [{"changed": ["uat"]}]
    vault.fake.put("flowyard/production/shared", {"token": "t"}, {"flowyard": vault.key(Project, "finance")})
    before = set(vault.fake.entries)
    vault.make("Reference", production={}, references={"production": {"token": "shared#token"}})
    assert set(vault.fake.entries) == before  # nothing typed: no empty secret beside it


def test_a_secret_with_an_odd_name_or_one_not_to_be_read_stops_nothing(vault):
    carried = {"flowyard": vault.key(Project, "finance")}
    vault.fake.put("flowyard/uat/api of the shop", {"token": "t"}, carried)
    vault.fake.put("flowyard/uat/secret", {"token": "t"}, carried)
    vault.fake.put("flowyard/uat/shared", {"token": "t", "a#b": "no name of one"}, carried)
    vault.fake.forbidden |= {"metadata GET flowyard/uat/secret"}
    with vault.database.session() as db:
        client = connections.client(vault.box, connections.get(db, vault.store))
    assert [one.ref for one in client.list("uat")] == ["shared#token"]
    made = vault.make()
    with vault.database.session() as db:
        service.delete(db, vault.people["mia"], made, box=vault.box)


def test_a_long_vault_says_that_not_all_is_listed(vault, monkeypatch):
    from flowyard.secrets import vault as client_of_vault

    monkeypatch.setattr(client_of_vault, "MAX_SECRETS", 3)
    for number in range(3):
        vault.fake.put(f"flowyard/production/s{number}", {"token": "t"}, {})
    with vault.database.session() as db:
        client = connections.client(vault.box, connections.get(db, vault.store))
    assert len(client.list("production")) == 3 and not client.cut
    vault.fake.put("flowyard/production/s3", {"token": "t"}, {})
    assert len(client.list("production")) == 3 and client.cut


def test_a_referenced_secret_is_asked_for_by_its_name(vault, monkeypatch):
    """One past the cut of the list was refused with "does not carry the key of this project"."""
    from flowyard.secrets import vault as client_of_vault

    monkeypatch.setattr(client_of_vault, "MAX_SECRETS", 1)
    for name in ("a", "z"):
        vault.fake.put(f"flowyard/production/{name}", {"token": name}, {"flowyard": vault.key(Project, "finance")})
    made = vault.make(production={}, references={"production": {"token": "z#token"}})
    assert vault.read(made) == {"token": "z"}


def test_a_credential_opened_to_the_project_works_in_its_other_workflows_at_once(vault):
    made = vault.make(for_whole_project=False, workflow_id=vault.ids["Payments"])
    assert vault.read(made) == {"token": "s3cret-tok"}  # what was read is kept in memory, with the workflow's key
    vault.change(made, for_whole_project=True)
    assert vault.read(made, "Invoices") == {"token": "s3cret-tok"}
    [entry] = vault.fake.entries.values()
    assert entry["custom_metadata"]["flowyard"] == vault.key(Project, "finance")


# --- the sign-in ------------------------------------------------------------------------------------------------------

def test_the_end_of_a_token_is_a_refused_sign_in_and_an_outage(vault, monkeypatch):
    """Vault says 403 of a token that ended, as of a policy's no: the admins heard nothing."""
    from flowyard.notifications import events

    told = []
    monkeypatch.setattr(events, "record_apart", lambda name, key, failing, values: told.append((name, key, failing)))
    made = vault.make()
    vault.fake.forbidden.add(f"data GET {next(iter(vault.fake.entries))}")  # a policy's no: the token lives
    with pytest.raises(StepFailed) as failed:
        vault.read(made)
    assert failed.value.message == base.DENIED_SAYING and told == []
    vault.fake.forbidden.clear()
    vault.fake.token = "another"
    with pytest.raises(StepFailed) as failed:
        vault.read(made)
    assert failed.value.message == base.REFUSED_SAYING and told == [("store", f"store:{vault.store}", True)]


def test_a_token_of_one_s_own_is_renewed_before_it_ends(vault, monkeypatch, settings):
    from flowyard import watch
    from flowyard.notifications import events

    told = []
    monkeypatch.setattr(events, "store_said", lambda store, name, failed: told.append((name, failed and failed.message)))
    monkeypatch.setattr(watch, "SecretBox", lambda _key: vault.box)
    looking = watch.Watch(vault.database, settings)
    vault.fake.token_left, vault.fake.token_whole = 2000, 2_764_800
    looking._vaults()
    assert vault.fake.token_left == 2_764_800 and told == [("Store", None)]
    vault.fake.log.clear()
    looking._vaults()
    assert not [line for line in vault.fake.log if "renew-self" in line]  # not at every look
    vault.fake.token = "revoked"
    looking._vaults()
    assert told[-1] == ("Store", base.REFUSED_SAYING)


@pytest.mark.parametrize("lists", [True, False])
def test_a_token_that_may_not_ask_of_itself_is_alive(vault, monkeypatch, settings, lists):
    """One made without Vault's policy `default`: Test said its sign-in was refused, an alarm went out every ten minutes, and
    one secret it may not read made a refused sign-in of the whole list."""
    from flowyard import watch
    from flowyard.notifications import events

    told, no = [], (403, {"errors": ["1 error occurred:\n\t* permission denied\n\n"]})
    monkeypatch.setattr(events, "store_said", lambda store, name, failed: told.append(failed and failed.message))
    monkeypatch.setattr(watch, "SecretBox", lambda _key: vault.box)
    vault.fake.asked = lambda line: no if "/auth/token/" in line or not lists and "?list" in line else None
    looking = watch.Watch(vault.database, settings)
    made = vault.make()
    assert vault.read(made) == {"token": "s3cret-tok"}
    looking._vaults()
    assert told == [None, None]
    vault.fake.put("flowyard/production/theirs", {"token": "x"}, {})
    vault.fake.forbidden = {"metadata GET flowyard/production/theirs"}
    with vault.database.session() as db:
        client = connections.client(vault.box, connections.get(db, vault.store))
        if lists:
            assert connections.test(db, vault.people["owner"], vault.box, vault.store) is None
            assert len(client.list("production")) == 1
        with pytest.raises(base.StoreFailed) as failed:
            client.anew().read("production", "theirs#token")
        assert failed.value.message == base.DENIED_SAYING
    vault.fake.token = "revoked"
    looking._vaults()
    assert told[-1] == base.REFUSED_SAYING


def test_a_vault_s_own_words_never_repeat_what_was_sent(vault):
    """Nor the token Flowyard's sign-in gave, in an error page that shows the request."""
    with vault.database.session() as db:
        vault.store = connections.create(db, vault.people["owner"], vault.box, name="With a role", kind="vault", values={
            "address": vault.address, "auth": "approle", "role_id": "role-1", "secret_id": "secret-1"}).id
    vault.fake.asked = lambda line: (400, {"errors": ["cannot store {'token': 's3cret-tok'} for " + "".join(vault.fake.tokens)]}) \
        if line.startswith("POST /v1/secret/data/") else None
    with pytest.raises(projects.Invalid) as refused:
        vault.make()
    said = str(refused.value.problems[0].values)
    assert "s3cret-tok" not in said and "••••" in said and len(vault.fake.tokens) == 1 and not any(one in said for one in vault.fake.tokens)


def test_a_vault_s_redirect_is_said_not_followed(vault):
    """A 307 takes the body along: the values being written went wherever it said."""
    from tests.fakes.http import Handler, serving

    got = []

    class Elsewhere(Handler):
        def do_GET(self):
            got.append(self.path)
            self.answer(200, {})

    class Moved(Handler):
        def do_GET(self):
            self.answer(307, Location=f"http://{elsewhere}{self.path}")

    with serving(Elsewhere) as elsewhere, serving(Moved) as moved, vault.database.session() as db:
        store = connections.create(db, vault.people["owner"], vault.box, name="Moved", kind="vault",
                                   values={"address": f"http://{moved}", "auth": "token", "token": "t"})
        with pytest.raises(base.StoreFailed) as failed:
            connections.test(db, vault.people["owner"], vault.box, store.id)
        assert "enter that address" in base.words(failed.value, "en") and elsewhere in base.words(failed.value, "en")
    assert got == []
