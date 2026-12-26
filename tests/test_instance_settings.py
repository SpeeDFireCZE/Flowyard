# SPDX-License-Identifier: AGPL-3.0-or-later
"""Instance settings stored as rows; secrets encrypted; the default language."""
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from flowyard import encrypted, i18n, instance_settings
from flowyard.models import AuditEvent, Credential, Setting, User, utcnow
from flowyard.secret_box import SecretBox

BOX = SecretBox(Fernet.generate_key().decode())


def test_get_default_and_set(database):
    with database.session() as session:
        assert instance_settings.get(session, "missing") is None
        instance_settings.set(session, "color", "teal")
    with database.session() as session:
        assert instance_settings.get(session, "color") == "teal"
        instance_settings.set(session, "color", "blue")
    with database.session() as session:
        assert instance_settings.get(session, "color") == "blue"


def test_secret_setting_stored_encrypted(database):
    with database.session() as session:
        instance_settings.set_secret(session, "smtp_password", "hunter2-long", BOX)
    with database.session() as session:
        row = session.get(Setting, "smtp_password")
        assert row.is_secret is True
        assert row.value.startswith("v1:") and "hunter2" not in row.value
        assert instance_settings.get_secret(session, "smtp_password", BOX) == "hunter2-long"
        assert instance_settings.get_secret(session, "nothing", BOX) is None


def test_plain_get_refuses_secret_rows(database):
    with database.session() as session:
        instance_settings.set_secret(session, "smtp_password", "hunter2-long", BOX)
    with database.session() as session:
        with pytest.raises(ValueError):
            instance_settings.get(session, "smtp_password")


def test_set_default_language_audits(database):
    with database.session() as session:
        owner = User(email="o@example.com", name="Owner", instance_role="admin")
        session.add(owner)
        session.flush()
        instance_settings.set_default_language(session, "cs", actor=owner, ip="10.0.0.2")
    with database.session() as session:
        assert instance_settings.stored_default_language(session) == "cs"
        event = session.scalar(select(AuditEvent))
    # Nothing was stored before (the instance was in English), which the record says as None.
    assert (event.action, event.details) == ("settings.default_language_changed", {"from": None, "to": "cs"})


def _owner(session) -> User:
    owner = User(email="o@example.com", name="Owner", instance_role="admin")
    session.add(owner)
    session.flush()
    return owner


def _untouched(session) -> bool:
    """Nothing new, changed or deleted waits in the session to be written."""
    return not (session.new or session.deleted or [row for row in session.dirty if session.is_modified(row)])


def test_set_default_language_to_the_stored_one_changes_nothing(database):
    with database.session() as session:
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
    with database.session() as session:
        owner = _owner(session)
        session.flush()
        instance_settings.set_default_language(session, "cs", actor=owner, ip=None)
        assert _untouched(session)
    with database.session() as session:
        assert instance_settings.stored_default_language(session) == "cs"
        assert session.scalar(select(AuditEvent)) is None


def test_set_default_language_rejects_unknown(database):
    with database.session() as session:
        owner = User(email="o@example.com", name="Owner", instance_role="admin")
        session.add(owner)
        session.flush()
        with pytest.raises(ValueError):
            instance_settings.set_default_language(session, "xx", actor=owner, ip=None)


def test_stored_default_language_is_none_until_chosen(database):
    with database.session() as session:
        assert instance_settings.stored_default_language(session) is None
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "xx")  # a language no longer shipped
    with database.session() as session:
        assert instance_settings.stored_default_language(session) is None
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
    with database.session() as session:
        assert instance_settings.stored_default_language(session) == "cs"


@pytest.mark.parametrize(("stored", "expected"), [("cs", "cs"), ("en", "en"), (None, "en"), ("xx", "en")],
                         ids=["stored-cs", "stored-en", "nothing", "no-longer-shipped"])
def test_instance_language_of_a_request_without_a_choice(database, stored, expected):
    """The stored default, else English: one answer for the pages, My account and the API."""
    with database.session() as session:
        if stored:
            instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, stored)
    with database.session() as session:
        assert instance_settings.instance_language(session) == expected


def test_stored_language_wins_over_the_browser(client, owner):
    with client.app.state.database.session() as session:
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "en")
    page = client.get("/login", headers={"Accept-Language": "cs"})
    assert '<html lang="en"' in page.text
    assert i18n.translate("Sign in", "en") in page.text


def test_without_a_stored_language_pages_are_english_whatever_the_browser_asks(client, owner):
    """English is the source and the default; Czech is a translation somebody chooses, never
    picked from the browser's Accept-Language."""
    for header in ("cs-CZ,cs;q=0.9,en;q=0.8", "cs", "de-DE"):
        page = client.get("/login", headers={"Accept-Language": header}).text
        assert '<html lang="en"' in page and i18n.translate("Sign in", "en") in page, header


def test_get_secret_refuses_plain_rows(database):
    with database.session() as session:
        instance_settings.set(session, "color", "teal")
    with database.session() as session:
        with pytest.raises(ValueError):
            instance_settings.get_secret(session, "color", BOX)


def test_first_start_stores_the_encryption_key_id(database, tmp_path):
    key = Fernet.generate_key().decode()
    instance_settings.check_encryption_key(database, key, tmp_path / "encryption_key")
    with database.session() as session:
        assert instance_settings.get(session, instance_settings.ENCRYPTION_KEY_ID_KEY) == SecretBox.key_id(key)


def test_same_encryption_key_starts_again(database, tmp_path):
    key = Fernet.generate_key().decode()
    instance_settings.check_encryption_key(database, key, tmp_path / "encryption_key")
    instance_settings.check_encryption_key(database, key, tmp_path / "encryption_key")


def test_different_encryption_key_refused_while_a_secret_is_stored(database, tmp_path):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    instance_settings.check_encryption_key(database, old, tmp_path / "encryption_key")
    with database.session() as session:
        instance_settings.set_secret(session, "smtp_password", "hunter2-long", SecretBox(old))
    with pytest.raises(instance_settings.EncryptionKeyChanged) as err:
        instance_settings.check_encryption_key(database, new, tmp_path / "encryption_key")
    message = str(err.value)
    assert "FLOWYARD_ENCRYPTION_KEY" in message and str(tmp_path / "encryption_key") in message
    assert "python manage.py forget-encryption-key --discard-secrets" in message  # the last resort
    assert old not in message and new not in message
    with database.session() as session:  # the remembered key stays the old one
        assert instance_settings.get(session, instance_settings.ENCRYPTION_KEY_ID_KEY) == SecretBox.key_id(old)


def test_different_encryption_key_adopted_while_nothing_is_encrypted(database, tmp_path, caplog):
    """A lost data directory before anything was encrypted: the new key is taken over, loudly."""
    import logging

    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    instance_settings.check_encryption_key(database, old, tmp_path / "encryption_key")
    with database.session() as session:
        instance_settings.set(session, "color", "teal")  # a plain setting does not hold the key back
    with caplog.at_level(logging.WARNING, logger="flowyard.instance_settings"):
        instance_settings.check_encryption_key(database, new, tmp_path / "encryption_key")
    old_id, new_id = SecretBox.key_id(old), SecretBox.key_id(new)
    with database.session() as session:
        assert instance_settings.get(session, instance_settings.ENCRYPTION_KEY_ID_KEY) == new_id
        events = list(session.scalars(select(AuditEvent)))
    assert [(e.action, e.actor_id, e.details) for e in events] == [
        ("settings.encryption_key_replaced", None, {"from_id": old_id, "to_id": new_id})]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert old_id in text and new_id in text and str(tmp_path / "encryption_key") in text
    assert old not in caplog.text and new not in caplog.text
    instance_settings.check_encryption_key(database, new, tmp_path / "encryption_key")  # starts again quietly
    with database.session() as session:
        assert len(list(session.scalars(select(AuditEvent)))) == 1


def test_encryption_key_id_stored_by_a_concurrent_start(database, tmp_path, monkeypatch):
    """Two processes starting at once: the one that loses the race compares with the winner's key."""
    winner, loser = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    with database.session() as session:
        instance_settings.set(session, instance_settings.ENCRYPTION_KEY_ID_KEY, SecretBox.key_id(winner))
    real_get, reads = instance_settings.get, []

    def get_before_the_winner_committed(db, key):
        reads.append(key)
        return None if len(reads) == 1 else real_get(db, key)

    monkeypatch.setattr(instance_settings, "get", get_before_the_winner_committed)
    instance_settings.check_encryption_key(database, winner, tmp_path / "encryption_key")
    reads.clear()
    with pytest.raises(instance_settings.EncryptionKeyChanged):
        instance_settings.check_encryption_key(database, loser, tmp_path / "encryption_key")


@pytest.mark.empty_database  # a new database, no schema yet
def test_key_check_before_migration_skips_a_new_database(database_url, tmp_path):
    from sqlalchemy import inspect

    from flowyard.db import Database

    database = Database(database_url)
    instance_settings.check_encryption_key_before_migration(database, Fernet.generate_key().decode(),
                                                            tmp_path / "encryption_key")
    assert inspect(database.engine).get_table_names() == []  # nothing created before the migration
    database.dispose()


def test_key_check_before_migration_refuses_while_a_secret_is_stored(database, tmp_path):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    instance_settings.check_encryption_key(database, old, tmp_path / "encryption_key")
    with database.session() as session:
        instance_settings.set_secret(session, "smtp_password", "hunter2-long", SecretBox(old))
    with pytest.raises(instance_settings.EncryptionKeyChanged) as err:
        instance_settings.check_encryption_key_before_migration(database, new, tmp_path / "encryption_key")
    assert "forget-encryption-key" in str(err.value)
    instance_settings.check_encryption_key_before_migration(database, old, tmp_path / "encryption_key")


def test_key_check_before_migration_leaves_taking_over_to_the_check_after_it(database, tmp_path):
    """Nothing encrypted: let the start go on; the key is taken over on the migrated schema."""
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    instance_settings.check_encryption_key(database, old, tmp_path / "encryption_key")
    instance_settings.check_encryption_key_before_migration(database, new, tmp_path / "encryption_key")
    with database.session() as session:
        assert instance_settings.get(session, instance_settings.ENCRYPTION_KEY_ID_KEY) == SecretBox.key_id(old)
        assert session.scalar(select(AuditEvent)) is None


# columns named as a secret that keep none, or only its hash
PLAIN_COLUMNS = {"approvals.token_hash", "approvals.values", "api_keys.token_hash", "executions.error_values",
                 "maintenance_tasks.message_values", "password_links.token_hash", "settings.is_secret",
                 "user_sessions.token_hash"}


def test_every_encrypted_column_is_known_to_the_key_guard():
    """Review of plan 28, I3: a table that keeps a value encrypted with the instance's key holds a changed key
    back and goes with forget-encryption-key. OAuth2's tokens, Jira's signing secret and what a waiting run resumes
    from were missing (audit of 24. 12.): a new column with such a name is in encrypted.PLACES or said plain here."""
    import re

    from flowyard.models import Base

    known = {f"{column.class_.__tablename__}.{column.key}" for place in encrypted.PLACES for column in place.columns}
    named = {f"{table.name}.{column.name}" for table in Base.metadata.tables.values() for column in table.columns
             if re.search("secret|token|encrypted|values|snapshot", column.name)}
    assert named - PLAIN_COLUMNS == known - {"settings.value"}


@pytest.mark.parametrize("kind", ["oauth", "jira", "waiting"])
def test_oauth_tokens_jira_s_secret_and_a_waiting_run_hold_a_changed_key_back(database, tmp_path, kind):
    from flowyard.models import Approval, JiraWebhook, OAuthToken
    from tests._world import build
    from tests.test_run_upkeep import make_run

    _people, ids = build(database)
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    box = SecretBox(old)
    instance_settings.check_encryption_key(database, old, tmp_path / "encryption_key")
    run_id = make_run(database, ids["Invoices"], status="waiting")
    with database.session() as session:
        if kind == "oauth":
            credential = Credential(project_id=ids["finance"], name="O", name_key="o", type="oauth2")
            session.add(credential)
            session.flush()
            session.add(OAuthToken(credential_id=credential.id, environment="uat", access_token=box.encrypt("a"),
                                   refresh_token=box.encrypt("r")))
        elif kind == "jira":
            session.add(JiraWebhook(workflow_id=ids["Invoices"], node_id="j", environment="uat", state="registered",
                                    fingerprint="f", signing_secret=box.encrypt("s"), signature_seen=True))
        else:
            session.add(Approval(execution_id=run_id, node_id="a", token_hash="t", mode="link", approvers=[],
                                 created_at=utcnow(), snapshot=box.encrypt("{}").encode()))
    with pytest.raises(instance_settings.EncryptionKeyChanged):
        instance_settings.check_encryption_key(database, new, tmp_path / "encryption_key")
    assert instance_settings.forget_encryption_key(database, new) == 1
    with database.session() as session:
        assert session.scalars(select(OAuthToken)).all() == []  # connected again once its values are entered again
        assert [(row.signing_secret, row.signature_seen) for row in session.scalars(select(JiraWebhook))] in \
            ([], [(None, False)])
        assert [row.snapshot for row in session.scalars(select(Approval))] in ([], [None])


@pytest.mark.empty_database
def test_a_column_of_a_later_version_is_not_asked_for_before_the_migration(database_url):
    from alembic import command

    from flowyard.db import Database
    from tests.test_migrations import _migrate

    _migrate(database_url, command.upgrade, "0050")  # jira_webhooks is there, its signing_secret comes with 0051
    database = Database(database_url)
    with database.session() as session:
        assert instance_settings.count_encrypted_values(session) == 0
    database.dispose()


def test_webhook_tokens_and_vault_sign_ins_hold_a_changed_key_back_and_go_with_it(database, tmp_path):
    from flowyard.models import SecretStore, WebhookToken
    from tests._world import build

    _people, ids = build(database)
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    instance_settings.check_encryption_key(database, old, tmp_path / "encryption_key")
    with database.session() as session:
        session.add(WebhookToken(workflow_id=ids["Invoices"], node_id="w", environment="uat",
                                 token_encrypted=SecretBox(old).encrypt("fy_wh_x")))
    with pytest.raises(instance_settings.EncryptionKeyChanged):
        instance_settings.check_encryption_key(database, new, tmp_path / "encryption_key")
    with database.session() as session:
        session.add(SecretStore(name="Vault", kind="vault", settings={}, secret=SecretBox(old).encrypt("{}")))
    assert instance_settings.forget_encryption_key(database, new) == 2
    with database.session() as session:
        assert session.scalars(select(WebhookToken)).all() == []  # none yet: the step's panel makes new ones
        assert [store.secret for store in session.scalars(select(SecretStore))] == [None]  # entered again by an admin
