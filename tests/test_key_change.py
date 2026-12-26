# SPDX-License-Identifier: AGPL-3.0-or-later
"""manage.py change-encryption-key (plan 83): everything that is encrypted is written with a new key, the old one stays
beside it; what an older key still wrote is read at the next start, and a backup made with it is restored."""
from __future__ import annotations

import http.server
import json
import stat
import threading

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import inspect, select, text, update
from sqlalchemy.exc import OperationalError

import manage
from flowyard import backups, encrypted, instance_settings, key_change
from flowyard.db import Database
from flowyard.dbmigrate import upgrade_to_head
from flowyard.instance_settings import EncryptionKeyChanged
from flowyard.models import (Approval, AuditEvent, Credential, JiraWebhook, OAuthToken, OidcProvider, SecretStore, Setting,
                             WebhookToken, utcnow)
from flowyard.secret_box import SecretBox
from tests._world import build
from tests.fakes import odd
from tests.test_run_upkeep import make_run


@pytest.fixture
def instance(tmp_path, database_url, monkeypatch):
    """An instance with something in every place a key writes to: (its key, its data folder)."""
    data = tmp_path / "data"
    for name, value in (("FLOWYARD_DATA_DIR", str(data)), ("FLOWYARD_DATABASE_URL", database_url), ("FLOWYARD_PORT", "1")):
        monkeypatch.setenv(name, value)
    for name in ("FLOWYARD_ENCRYPTION_KEY", "FLOWYARD_NEW_ENCRYPTION_KEY"):
        monkeypatch.delenv(name, raising=False)
    upgrade_to_head(database_url)
    key = manage.load_settings().encryption_key
    with Database(database_url) as database:
        instance_settings.check_encryption_key(database, key, data / "encryption_key")
        fill(database, SecretBox(key))
    return key, data


def fill(database, box):
    _people, ids = build(database)
    run_id = make_run(database, ids["Invoices"], status="waiting")
    with database.session() as db:
        credential = Credential(project_id=ids["finance"], name="Mail", name_key="mail", type="smtp",
                                production_values=box.encrypt('{"password": "one"}'),
                                uat_values=box.encrypt('{"password": "two"}'))
        db.add(credential)
        db.flush()
        db.add_all([
            Setting(key="smtp_password", value=box.encrypt("hunter2-long"), is_secret=True),
            OidcProvider(name="SSO", issuer="https://sso.example.com", client_id="c", client_secret=box.encrypt("client")),
            OAuthToken(credential_id=credential.id, environment="uat", access_token=box.encrypt("access"),
                       refresh_token=None),
            SecretStore(name="Vault", kind="vault", settings={}, secret=box.encrypt('{"token": "t"}')),
            WebhookToken(workflow_id=ids["Invoices"], node_id="w", environment="uat",
                         token_encrypted=box.encrypt("fy_wh_x")),
            JiraWebhook(workflow_id=ids["Invoices"], node_id="j", environment="uat", state="registered", fingerprint="f",
                        signing_secret=box.encrypt("signing"), signature_seen=True),
            Approval(execution_id=run_id, node_id="a", token_hash="t", mode="link", approvers=[], created_at=utcnow(),
                     snapshot=box.encrypt("žluťoučký " * 5000).encode())])


def stored(database_url):
    """{(table, its row, column): the value as it is kept} of every place."""
    found = {}
    with Database(database_url) as database, database.session() as db:
        for place in encrypted.PLACES:
            keys = inspect(place.model).primary_key
            for row in db.execute(select(*keys, *place.columns).where(place.rows)):
                for column, value in zip(place.columns, row[len(keys):], strict=True):
                    if value is not None:
                        where = place.model.__tablename__, row[0], column.key
                        found[where] = value.decode() if isinstance(value, bytes) else value
    return found


def read_with(key, kept):
    return {place: SecretBox(key).decrypt(value) for place, value in kept.items()}


def beside(data, key):
    """The file a key is kept in once another one is in use."""
    return data / f"encryption_key.{SecretBox.key_id(key)}"


def recorded(database_url):
    with Database(database_url) as database:
        return instance_settings.encryption_key_status(database)[0]


def audited(database_url):
    with Database(database_url) as database, database.session() as db:
        return list(db.scalars(select(AuditEvent.details).where(AuditEvent.action == "settings.encryption_key_changed")))


def start(database_url):
    """What the start of a server does about its key; that key."""
    settings = manage.load_settings()
    key, key_file = settings.encryption_key, settings.data_dir / "encryption_key"
    with Database(database_url) as database:
        instance_settings.check_encryption_key_before_migration(database, key, key_file)
        instance_settings.check_encryption_key(database, key, key_file)
    return key


def break_off(monkeypatch):
    """The command stopped once the new key is in its file and before anything is written with it: the power went, or the
    database."""
    def stopped(*_given):
        raise KeyboardInterrupt

    with monkeypatch.context() as broken:
        broken.setattr(key_change, "encrypt_anew", stopped)
        assert manage.main(["change-encryption-key", "--yes"]) == 130


def test_both_keys_are_on_the_disk_before_anything_is_written_with_the_new_one(instance, monkeypatch):
    """Their names too: a folder that lost the power knows nothing of a file it was only just given."""
    old, data = instance
    seen, real = [], key_change.on_the_disk
    monkeypatch.setattr(key_change, "on_the_disk", lambda folder: (seen.append((folder, sorted(one.name for one in folder.glob("encryption_key*")))),
                                                                   real(folder)))
    break_off(monkeypatch)
    assert seen == [(data, sorted(["encryption_key", beside(data, old).name]))]


def test_every_secret_is_written_with_a_new_key_and_the_old_one_stays_beside(instance, database_url, capsys):
    old, data = instance
    key_file, kept = data / "encryption_key", beside(data, old)
    before = stored(database_url)
    assert {table for table, *_rest in before} == {place.model.__tablename__ for place in encrypted.PLACES}
    assert manage.main(["change-encryption-key", "--yes"]) == 0
    new, after = key_file.read_text(), stored(database_url)
    assert old != new and read_with(new, after) == read_with(old, before) and not set(before.values()) & set(after.values())
    assert kept.read_text() == old and [stat.S_IMODE(one.stat().st_mode) for one in (kept, key_file)] == [0o600, 0o600]
    assert recorded(database_url) == SecretBox.key_id(new)
    assert audited(database_url) == [
        {"from_id": SecretBox.key_id(old), "to_id": SecretBox.key_id(new), "values": len(before)}]
    [made] = backups.listing(data / "backups")
    assert (made.meta["kind"], made.meta["key_id"]) == ("before-key-change", SecretBox.key_id(old))
    out = capsys.readouterr().out
    assert str(kept) in out and f"{len(before)} stored value(s)" in out and old not in out and new not in out


def test_it_says_what_it_does_first(instance, database_url, capsys):
    old, data = instance
    before = stored(database_url)
    assert manage.main(["change-encryption-key"]) == 1
    assert "--yes" in capsys.readouterr().err
    assert stored(database_url) == before and (data / "encryption_key").read_text() == old
    assert not (data / "backups").exists()


def test_a_running_flowyard_is_stopped_first(instance, database_url, monkeypatch, capsys):
    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status": "ok", "database": "ok"}')

        def log_message(self, *_given):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("FLOWYARD_PORT", str(server.server_address[1]))
    before = stored(database_url)
    try:
        assert manage.main(["change-encryption-key", "--yes"]) == 1
    finally:
        server.shutdown()
        server.server_close()
    assert "still runs" in capsys.readouterr().err and stored(database_url) == before


def test_something_else_on_the_port_is_no_flowyard(instance, database_url, monkeypatch):
    with odd.listening(lambda connection: connection.sendall(b"220 mail.example.com ESMTP\r\n")) as port:
        monkeypatch.setenv("FLOWYARD_PORT", str(port))
        assert manage.main(["change-encryption-key", "--yes"]) == 0


def test_a_key_of_the_environment_is_given_not_made(instance, database_url, monkeypatch, capsys):
    old, data = instance
    (data / "encryption_key").unlink()  # the key is nowhere on the disk, and stays so
    monkeypatch.setenv("FLOWYARD_ENCRYPTION_KEY", old)
    before = stored(database_url)
    assert manage.main(["change-encryption-key", "--yes"]) == 1
    assert "FLOWYARD_NEW_ENCRYPTION_KEY" in capsys.readouterr().err and stored(database_url) == before
    for wrong, said in (("no key", "not a valid encryption key"), (old, "the same")):
        monkeypatch.setenv("FLOWYARD_NEW_ENCRYPTION_KEY", wrong)
        assert manage.main(["change-encryption-key", "--yes"]) == 1 and said in capsys.readouterr().err
    new = Fernet.generate_key().decode()
    monkeypatch.setenv("FLOWYARD_NEW_ENCRYPTION_KEY", new)
    assert manage.main(["change-encryption-key", "--yes"]) == 0
    assert read_with(new, stored(database_url)) == read_with(old, before)
    assert "Set FLOWYARD_ENCRYPTION_KEY" in capsys.readouterr().out and not list(data.glob("encryption_key*"))


def test_a_change_that_broke_off_goes_on_at_the_next_start(instance, database_url, monkeypatch):
    old, data = instance
    before = stored(database_url)
    break_off(monkeypatch)
    assert stored(database_url) == before and (data / "encryption_key").read_text() != old
    new = start(database_url)
    assert read_with(new, stored(database_url)) == read_with(old, before)
    assert recorded(database_url) == SecretBox.key_id(new)


def test_a_database_that_fails_then_is_said_with_the_truth(instance, database_url, monkeypatch, capsys):
    """The new key was in its file by then, and the last words were "nothing was changed"."""
    _old, data = instance

    def away(*_given):
        raise OperationalError("UPDATE", {}, Exception("disk full"))

    monkeypatch.setattr(key_change, "encrypt_anew", away)
    assert manage.main(["change-encryption-key", "--yes"]) == 1
    said = capsys.readouterr().err
    assert "disk full" in said and f"The new key is in {data / 'encryption_key'}" in said and "nothing was changed" not in said


def test_or_when_it_is_asked_for_again(instance, database_url, monkeypatch):
    old, data = instance
    before = stored(database_url)
    break_off(monkeypatch)
    begun = (data / "encryption_key").read_text()
    assert manage.main(["change-encryption-key", "--yes"]) == 0
    assert (data / "encryption_key").read_text() == begun  # it ends what was begun, with no third key
    assert read_with(begun, stored(database_url)) == read_with(old, before)


def test_what_a_server_that_was_not_stopped_wrote_with_the_old_key_is_read(instance, database_url):
    old, _data = instance
    assert manage.main(["change-encryption-key", "--yes"]) == 0
    with Database(database_url) as database, database.session() as db:
        instance_settings.set_secret(db, "ldap.bind_password", "saved meanwhile", SecretBox(old))
    new = start(database_url)
    kept = stored(database_url)
    assert read_with(new, kept)["settings", "ldap.bind_password", "value"] == "saved meanwhile"
    assert audited(database_url)[-1] == {"from_id": SecretBox.key_id(old), "to_id": SecretBox.key_id(new), "values": 1}
    start(database_url)  # nothing left: nothing is written again
    assert stored(database_url) == kept


def test_a_waiting_run_whose_data_are_damaged_stops_neither_the_change_nor_a_start(instance, database_url, capsys):
    """One byte that is no UTF-8: the command ended in a traceback with the new key in its file, and so did every start."""
    old, _data = instance
    broken = f"v1:{SecretBox.key_id(old)}:".encode() + b"\xff\xfe not a text"
    with Database(database_url) as database, database.session() as db:
        db.execute(update(Approval).values(snapshot=broken))
    assert manage.main(["change-encryption-key", "--yes"]) == 0
    assert "1 value(s) could not be read" in capsys.readouterr().out
    start(database_url)
    with Database(database_url) as database, database.session() as db:
        assert db.scalar(select(Approval.snapshot)) == broken


def test_a_value_deleted_meanwhile_is_no_error(instance, database_url, monkeypatch):
    """A server that was not stopped deletes a credential between the two looks at it."""
    old, _data = instance
    with Database(database_url) as database, database.session() as db:
        monkeypatch.setattr(db, "scalar", lambda *_given, **_more: None)
        assert key_change.encrypt_anew(db, {SecretBox.key_id(old): old}, Fernet.generate_key().decode()) == ({}, 0)


def test_a_value_nobody_can_read_stays_and_is_said(instance, database_url, capsys):
    old, _data = instance
    damaged = f"v1:{SecretBox.key_id(old)}:damaged"
    with Database(database_url) as database, database.session() as db:
        db.execute(text("UPDATE settings SET value = :value WHERE key = 'smtp_password'"), {"value": damaged})
    assert manage.main(["change-encryption-key", "--yes"]) == 0
    assert "1 value(s) could not be read" in capsys.readouterr().out
    assert stored(database_url)["settings", "smtp_password", "value"] == damaged


def test_a_key_that_is_not_the_instance_s_changes_nothing(instance, database_url, monkeypatch, capsys):
    before = stored(database_url)
    monkeypatch.setenv("FLOWYARD_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("FLOWYARD_NEW_ENCRYPTION_KEY", Fernet.generate_key().decode())
    assert manage.main(["change-encryption-key", "--yes"]) == 1
    assert "is not the one this instance uses" in capsys.readouterr().err and stored(database_url) == before


def test_a_new_instance_has_no_key_to_change(tmp_path, database_url, monkeypatch, capsys):
    monkeypatch.setenv("FLOWYARD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FLOWYARD_DATABASE_URL", database_url)
    assert manage.main(["change-encryption-key", "--yes"]) == 0
    assert "No encryption key is recorded yet" in capsys.readouterr().out


def test_a_backup_made_with_the_key_before_is_restored_while_that_key_is_kept(instance, database_url, capsys):
    """The owner to the audit: a backup nobody can restore is worth nothing."""
    old, data = instance
    before = stored(database_url)
    assert manage.main(["backup"]) == 0
    [made] = backups.listing(data / "backups")
    assert manage.main(["change-encryption-key", "--yes"]) == 0
    assert manage.main(["restore", str(made.path), "--yes"]) == 0
    new = start(database_url)
    assert read_with(new, stored(database_url)) == read_with(old, before)
    beside(data, old).unlink()
    capsys.readouterr()
    assert manage.main(["restore", str(made.path), "--yes"]) == 1
    said = capsys.readouterr().err
    assert "another encryption key" in said and beside(data, old).name in said


def test_only_a_file_that_holds_the_key_it_names_is_one(tmp_path):
    key = Fernet.generate_key().decode()
    beside(tmp_path, key).write_text(key + "\n")
    (tmp_path / "encryption_key.0123abcd").write_text(key)
    (tmp_path / "encryption_key.old").write_text(key)
    (tmp_path / "encryption_key.89abcdef").mkdir()
    assert key_change.kept_keys(tmp_path) == {SecretBox.key_id(key): key}
    assert key_change.kept_keys(tmp_path / "nowhere") == {}


def test_the_page_says_why_such_a_backup_was_made(client, owner):
    from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, login

    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="before-key-change")
    assert json.loads(made.meta_path.read_text())["kind"] == "before-key-change"
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    assert "Before a new encryption key" in client.get("/settings?section=tasks").text


def test_no_other_key_is_taken_over_while_one_is_kept(instance, database_url, monkeypatch):
    """Neither a third one nor the one before the change: only what the recorded key wrote is written anew."""
    old, _data = instance
    assert manage.main(["change-encryption-key", "--yes", "--no-backup-first"]) == 0
    before = stored(database_url), recorded(database_url)
    for key in (Fernet.generate_key().decode(), old):
        monkeypatch.setenv("FLOWYARD_ENCRYPTION_KEY", key)
        with pytest.raises(EncryptionKeyChanged):
            start(database_url)
        assert (stored(database_url), recorded(database_url)) == before
