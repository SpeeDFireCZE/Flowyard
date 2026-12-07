# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner, 7. 12.: where new credentials keep their values. An admin chooses the place a new credential starts
with (Flowyard or a connected vault) and whether people may choose another; with the choice off, a credential is
kept there whatever the form says (an admin still chooses). The credentials list says where each is kept, and an
admin moves one to another place (its own secrets go, as an edit's move)."""
from __future__ import annotations

import pytest

from flowyard import instance_settings
from flowyard.credentials import places, service
from flowyard.models import AuditEvent, Credential
from flowyard.projects import Invalid
from flowyard.roles import Forbidden
from flowyard.models import Project
from tests.test_vault_credentials import BOX, key, make, own_entry, vault, world  # noqa: F401 - the fixtures


def test_a_new_credential_starts_in_the_place_an_admin_chose_and_people_may_choose_another(world, vault):  # noqa: F811
    database, people, ids = world
    _fake, store = vault
    with database.session() as db:
        assert instance_settings.credential_store_default(db) is None  # Flowyard, until an admin chooses
        instance_settings.set_credential_store_policy(db, store, locked=False, actor=people["owner"], ip=None)
        db.commit()
        assert (instance_settings.credential_store_default(db), instance_settings.credential_store_locked(db)) == \
            (store, False)
        assert db.query(AuditEvent).filter(AuditEvent.action == "settings.credential_store_changed").count() == 1
    kept_here = make(database, people, ids, None, name="Here")  # the person chose Flowyard
    with database.session() as db:
        assert db.get(Credential, kept_here).store_id is None


def test_with_the_choice_off_a_person_s_credential_goes_to_the_admin_s_place(world, vault):  # noqa: F811
    database, people, ids = world
    fake, store = vault
    with database.session() as db:
        instance_settings.set_credential_store_policy(db, store, locked=True, actor=people["owner"], ip=None)
        db.commit()
    made = make(database, people, ids, None, name="Forced")  # Mia chose Flowyard: refused quietly, kept in the vault
    with database.session() as db:
        assert db.get(Credential, made).store_id == store
        assert own_entry(fake)  # its value went into the vault
        service.update(db, people["mia"], BOX, made, store_id=None)  # an edit cannot move it out either
        db.commit()
        assert db.get(Credential, made).store_id == store


def test_a_default_place_that_is_gone_is_flowyard(world, vault):  # noqa: F811
    database, people, _ids = world
    _fake, store = vault
    with database.session() as db:
        instance_settings.set_credential_store_policy(db, store, locked=True, actor=people["owner"], ip=None)
        instance_settings.set(db, instance_settings.CREDENTIAL_STORE_KEY, "999999")
        db.commit()
        assert instance_settings.credential_store_default(db) is None
        with pytest.raises(ValueError):
            instance_settings.set_credential_store_policy(db, 999999, locked=False, actor=people["owner"], ip=None)


def test_an_admin_moves_a_credential_to_another_place(world, vault):  # noqa: F811
    database, people, ids = world
    fake, store = vault
    made = make(database, people, ids, None, name="Moved")
    with database.session() as db:
        with pytest.raises(Forbidden):
            places.move(db, people["mia"], BOX, made, store)  # only an admin of the instance
        places.move(db, people["owner"], BOX, made, store)
        db.commit()
        assert db.get(Credential, made).store_id == store and own_entry(fake)
        places.move(db, people["owner"], BOX, made, None)  # and back into Flowyard
        db.commit()
        assert db.get(Credential, made).store_id is None and not fake.entries
        assert db.query(AuditEvent).filter(AuditEvent.action == "credential.moved").count() == 2
        places.move(db, people["owner"], BOX, made, None)  # where it is already: nothing happens
        assert db.query(AuditEvent).filter(AuditEvent.action == "credential.moved").count() == 2


def test_a_credential_that_references_a_vault_s_secret_is_not_moved(world, vault):  # noqa: F811
    database, people, ids = world
    fake, store = vault
    with database.session() as db:
        project_key = key(db, Project, ids["finance"])
    fake.put("flowyard/production/shared/api", {"token": "shared-tok"}, {"flowyard": project_key})
    made = make(database, people, ids, store, name="Referenced", production={},
                references={"production": {"token": "shared/api#token"}})
    with database.session() as db:
        with pytest.raises(Invalid):
            places.move(db, people["owner"], BOX, made, None)
        assert db.get(Credential, made).store_id == store
        # Move… to the place it is in already changes nothing and refuses nothing (review of 7. 12.)
        assert places.move(db, people["owner"], BOX, made, store).store_id == store


def test_with_the_choice_off_an_edit_never_moves_a_credential_an_admin_placed(world, vault):  # noqa: F811
    """Security review of 7. 12. (L1): the default place Flowyard, the choice off, an admin moved a credential into a
    vault; its manager's edit that asked for Flowyard (the default) moved it back. With the choice off an edit keeps
    the place, whatever it asks."""
    database, people, ids = world
    fake, store = vault
    with database.session() as db:
        instance_settings.set_credential_store_policy(db, None, locked=True, actor=people["owner"], ip=None)
        db.commit()
    made = make(database, people, ids, None, name="Placed")
    with database.session() as db:
        places.move(db, people["owner"], BOX, made, store)
        db.commit()
        service.update(db, people["mia"], BOX, made, store_id=None)
        db.commit()
        assert db.get(Credential, made).store_id == store and own_entry(fake)
