# SPDX-License-Identifier: AGPL-3.0-or-later
"""The store of credentials' values (spec 2026-11-29-flowyard-credentials-design.md; plan 21, Task 1):
encrypted with the instance's key, by credential and environment, through one interface."""
from __future__ import annotations

from cryptography.fernet import Fernet
from sqlalchemy import select, text

from flowyard import instance_settings
from flowyard.credentials import store
from flowyard.models import Credential, utcnow
from flowyard.secret_box import SecretBox
from tests._world import build

BOX = SecretBox([Fernet.generate_key().decode()])


def made(database, ids, **values):
    with database.session() as db:
        credential = Credential(project_id=ids["finance"], name="Token", name_key="token", type="bearer",
                                created_at=utcnow(), updated_at=utcnow(), **values)
        db.add(credential)
        db.flush()
        return credential.id


def test_values_are_kept_encrypted_and_read_back_by_environment(database):
    _people, ids = build(database)
    credential_id = made(database, ids)
    with database.session() as db:
        credential = db.get(Credential, credential_id)
        store.put(db, BOX, credential, "production", {"token": "s3cret-prod"})
        store.put(db, BOX, credential, "uat", {"token": "s3cret-uat"})
    with database.session() as db:
        raw = db.execute(text("SELECT production_values, uat_values FROM credentials")).one()
        assert "s3cret" not in "".join(raw) and raw[0].startswith("v1:")
        credential = db.get(Credential, credential_id)
        assert store.get(BOX, credential, "production") == {"token": "s3cret-prod"}
        assert store.get(BOX, credential, "uat") == {"token": "s3cret-uat"}
        assert store.is_set(credential, "uat") and store.names(BOX, credential, "uat") == ["token"]
        store.delete(credential, "uat")
        assert store.get(BOX, credential, "uat") is None and not store.is_set(credential, "uat")


def test_a_new_key_reads_what_the_old_one_wrote():
    old = Fernet.generate_key().decode()
    written = Credential(name="T", name_key="t", type="bearer")
    store.put(None, SecretBox([old]), written, "production", {"token": "x"})
    assert store.get(SecretBox([Fernet.generate_key().decode(), old]), written, "production") == {"token": "x"}


def test_the_key_check_counts_the_values_and_forgetting_the_key_clears_them(database):
    _people, ids = build(database)
    credential_id = made(database, ids)
    with database.session() as db:
        before = instance_settings.count_encrypted_values(db)
        credential = db.get(Credential, credential_id)
        store.put(db, BOX, credential, "production", {"token": "x"})
    with database.session() as db:
        assert instance_settings.count_encrypted_values(db) == before + 1
        forgotten = [entry for entry in instance_settings._encrypted_rows() if entry[0] is Credential]
        assert forgotten and forgotten[0][2] == {"production_values": None, "uat_values": None}
        assert db.scalar(select(Credential.id)) == credential_id
