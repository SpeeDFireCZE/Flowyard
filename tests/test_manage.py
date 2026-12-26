# SPDX-License-Identifier: AGPL-3.0-or-later
"""manage.py: maintenance from the command line (no sign-in needed)."""
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, select, text

import manage
from flowyard import accounts, instance_settings, web_sessions
from flowyard.db import Database, make_engine
from flowyard.dbmigrate import head_revision, upgrade_to_head
from flowyard.models import AuditEvent, Setting, User, UserSession
from flowyard.secret_box import SecretBox


@pytest.fixture
def env(monkeypatch, tmp_path, database_url):
    monkeypatch.setenv("FLOWYARD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FLOWYARD_DATABASE_URL", database_url)
    for name in ("FLOWYARD_SECRET_KEY", "FLOWYARD_ENCRYPTION_KEY", "FLOWYARD_ADMIN_PASSWORD", "FLOWYARD_NEW_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    return database_url


def test_migrate_fresh_database(env, capsys):
    assert manage.main(["migrate"]) == 0
    assert head_revision() in capsys.readouterr().out


def test_create_owner_then_again_fails(env, monkeypatch, capsys):
    monkeypatch.setenv("FLOWYARD_ADMIN_PASSWORD", "owner-password-1")
    assert manage.main(["create-admin", "--email", "Owner@Example.com", "--name", "Olivia"]) == 0
    assert manage.main(["create-admin", "--email", "second@example.com", "--name", "Sam"]) == 1
    err = capsys.readouterr().err
    assert "already" in err and "Traceback" not in err
    db = Database(env)
    with db.session() as session:
        assert session.scalar(select(User.email)) == "owner@example.com"
    db.dispose()


def test_create_owner_bad_password(env, monkeypatch, capsys):
    monkeypatch.setenv("FLOWYARD_ADMIN_PASSWORD", "short")
    assert manage.main(["create-admin", "--email", "o@example.com", "--name", "O"]) == 1
    assert "at least 8 characters" in capsys.readouterr().err


def test_reset_password_changes_hash_and_revokes_sessions(env, monkeypatch, capsys):
    monkeypatch.setenv("FLOWYARD_ADMIN_PASSWORD", "owner-password-1")
    manage.main(["create-admin", "--email", "owner@example.com", "--name", "Olivia"])
    db = Database(env)
    with db.session() as session:
        web_sessions.create_session(session, session.scalar(select(User)), max_age=timedelta(hours=1))
    monkeypatch.setenv("FLOWYARD_NEW_PASSWORD", "brand-new-password")
    assert manage.main(["reset-password", "--email", "OWNER@example.com"]) == 0
    with db.session() as session:
        assert accounts.verify_password("brand-new-password", session.scalar(select(User.password_hash)))
        assert session.scalar(select(UserSession)) is None
        assert "user.password_reset_cli" in list(session.scalars(select(AuditEvent.action)))
    db.dispose()


def test_reset_password_ends_the_account_s_own_api_keys(env, monkeypatch, capsys):
    """As a password set in Settings or by a link: a key made with a stolen session went on working."""
    from flowyard import api_keys
    from flowyard.models import ApiKey

    _create_owner(monkeypatch)
    db = Database(env)
    with db.session() as session:
        api_keys.create_personal(session, session.scalar(select(User)), name="Script")
    monkeypatch.setenv("FLOWYARD_NEW_PASSWORD", "brand-new-password")
    assert manage.main(["reset-password", "--email", "owner@example.com"]) == 0
    with db.session() as session:
        assert session.scalars(select(ApiKey)).all() == []
    db.dispose()
    assert "1 API key(s) deleted" in capsys.readouterr().out


def _record_databases(monkeypatch) -> list:
    """manage.main's Database objects, to look at their connection pools."""
    created = []

    class RecordedDatabase(Database):
        def __init__(self, url):
            super().__init__(url)
            created.append(self)

    monkeypatch.setattr(manage, "Database", RecordedDatabase)
    return created


def _create_owner(monkeypatch):
    monkeypatch.setenv("FLOWYARD_ADMIN_PASSWORD", "owner-password-1")
    assert manage.main(["create-admin", "--email", "owner@example.com", "--name", "Olivia"]) == 0
    monkeypatch.delenv("FLOWYARD_ADMIN_PASSWORD")


def test_reset_password_prompts_with_no_open_transaction(env, monkeypatch, capsys):
    """While the administrator types, no database connection (and so no transaction) is held:
    on PostgreSQL an open one would sit "idle in transaction" and block migrations."""
    _create_owner(monkeypatch)
    databases = _record_databases(monkeypatch)
    connections_during_prompt = []

    def prompt(_text):
        connections_during_prompt.append(databases[0].engine.pool.checkedout())
        return "brand-new-password"

    monkeypatch.setattr(manage.getpass, "getpass", prompt)
    assert manage.main(["reset-password", "--email", "owner@example.com"]) == 0
    assert connections_during_prompt == [0, 0]
    db = Database(env)
    with db.session() as session:
        assert accounts.verify_password("brand-new-password", session.scalar(select(User.password_hash)))
    db.dispose()


def test_reset_password_account_removed_while_typing(env, monkeypatch, capsys):
    _create_owner(monkeypatch)
    db = Database(env)

    def prompt(_text):
        with db.session() as session:
            session.execute(delete(User))
        return "brand-new-password"

    monkeypatch.setattr(manage.getpass, "getpass", prompt)
    assert manage.main(["reset-password", "--email", "owner@example.com"]) == 1
    err = capsys.readouterr().err
    assert "owner@example.com" in err and "nothing was changed" in err and "Traceback" not in err
    with db.session() as session:
        assert session.scalar(select(AuditEvent).where(AuditEvent.action == "user.password_reset_cli")) is None
    db.dispose()


def test_reset_password_account_replaced_while_typing(env, monkeypatch, capsys):
    """While the administrator types, the account is deleted and another one gets its id
    (SQLite reuses the highest id after a delete): the new password must not land on it."""
    _create_owner(monkeypatch)
    db = Database(env)
    prompts = []

    def prompt(_text):
        prompts.append(_text)
        if len(prompts) == 1:
            with db.session() as session:
                user_id = session.scalar(select(User.id))
                session.execute(delete(User))
                session.add(User(id=user_id, email="other@example.com", name="Other",
                                 password_hash=accounts.hash_password("other-password-1")))
        return "brand-new-password"

    monkeypatch.setattr(manage.getpass, "getpass", prompt)
    assert manage.main(["reset-password", "--email", "owner@example.com"]) == 1
    err = capsys.readouterr().err
    assert "owner@example.com" in err and "nothing was changed" in err and "Traceback" not in err
    with db.session() as session:
        other = session.scalar(select(User))
        assert other.email == "other@example.com"
        assert accounts.verify_password("other-password-1", other.password_hash)
        assert session.scalar(select(AuditEvent).where(AuditEvent.action == "user.password_reset_cli")) is None
    db.dispose()


@pytest.mark.parametrize("command", [["create-admin", "--email", "o@example.com", "--name", "O"],
                                     ["reset-password", "--email", "owner@example.com"]])
def test_ctrl_c_at_password_prompt(env, monkeypatch, capsys, command):
    if command[0] == "reset-password":
        _create_owner(monkeypatch)

    def prompt(_text):
        raise KeyboardInterrupt

    monkeypatch.setattr(manage.getpass, "getpass", prompt)
    try:
        code = manage.main(command)
    except KeyboardInterrupt:
        pytest.fail("KeyboardInterrupt escaped manage.main (the user sees a traceback)")
    err = capsys.readouterr().err
    assert code != 0
    assert len(err.strip().splitlines()) == 1 and "Traceback" not in err


@pytest.mark.parametrize("command", [["create-admin", "--email", "o@example.com", "--name", "O"],
                                     ["reset-password", "--email", "owner@example.com"]])
@pytest.mark.parametrize("eof_at", [1, 2], ids=["first-prompt", "second-prompt"])
def test_end_of_input_at_password_prompt(env, monkeypatch, capsys, command, eof_at):
    """Ctrl-D, or a closed stdin in a script: one line on stderr, exit code 1, nothing changed."""
    if command[0] == "reset-password":
        _create_owner(monkeypatch)
    calls = []

    def prompt(_text):
        calls.append(_text)
        if len(calls) == eof_at:
            raise EOFError
        return "brand-new-password"

    monkeypatch.setattr(manage.getpass, "getpass", prompt)
    try:
        code = manage.main(command)
    except EOFError:
        pytest.fail("EOFError escaped manage.main (the user sees a traceback)")
    err = capsys.readouterr().err
    assert code == 1
    assert err.strip() == "No password given; nothing was changed."
    db = Database(env)
    with db.session() as session:
        if command[0] == "create-admin":
            assert session.scalar(select(User)) is None
        else:
            assert accounts.verify_password("owner-password-1", session.scalar(select(User.password_hash)))
    db.dispose()


def test_reset_password_refuses_a_directory_account(env, monkeypatch, capsys):
    _create_owner(monkeypatch)
    db = Database(env)
    with db.session() as session:
        session.add(User(email="dee@example.com", name="Dee", auth_source="ldap"))

    def prompt(_text):
        pytest.fail("asked for a password the directory account would not use")

    monkeypatch.setattr(manage.getpass, "getpass", prompt)
    assert manage.main(["reset-password", "--email", "Dee@example.com"]) == 1
    err = capsys.readouterr().err
    assert "dee@example.com is managed by its directory" in err and "Traceback" not in err
    with db.session() as session:
        assert session.scalar(select(User.password_hash).where(User.email == "dee@example.com")) is None
        assert session.scalar(select(AuditEvent).where(AuditEvent.action == "user.password_reset_cli")) is None
    db.dispose()


def test_reset_password_unknown_email(env, monkeypatch, capsys):
    monkeypatch.setenv("FLOWYARD_NEW_PASSWORD", "brand-new-password")
    assert manage.main(["reset-password", "--email", "nobody@example.com"]) == 1
    assert "No account" in capsys.readouterr().err


def test_config_error_exit_code(env, monkeypatch, capsys):
    monkeypatch.setenv("FLOWYARD_SECRET_KEY", "short")
    assert manage.main(["migrate"]) == 1
    err = capsys.readouterr().err
    assert "FLOWYARD_SECRET_KEY" in err and "Traceback" not in err


def test_database_too_new_exit_code(env, capsys):
    manage.main(["migrate"])
    engine = make_engine(env)
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'ffffffffffff'"))
    engine.dispose()
    assert manage.main(["migrate"]) == 1
    assert "newer" in capsys.readouterr().err


def test_create_owner_too_long_name(env, monkeypatch, capsys):
    monkeypatch.setenv("FLOWYARD_ADMIN_PASSWORD", "owner-password-1")
    assert manage.main(["create-admin", "--email", "o@example.com", "--name", "N" * 300]) == 1
    err = capsys.readouterr().err
    assert "at most 200 characters" in err and "Traceback" not in err


def test_create_owner_reports_failure_to_save(env, monkeypatch, capsys):
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    monkeypatch.setenv("FLOWYARD_ADMIN_PASSWORD", "owner-password-1")

    def failing_commit(self):
        raise OperationalError("COMMIT", {}, Exception("database is locked"))

    monkeypatch.setattr(Session, "commit", failing_commit)
    assert manage.main(["create-admin", "--email", "o@example.com", "--name", "O"]) == 1
    captured = capsys.readouterr()
    assert "created" not in captured.out and "Traceback" not in captured.err


def test_unreachable_database_shows_the_cause(env, monkeypatch, capsys):
    monkeypatch.setenv("FLOWYARD_DATABASE_URL", "postgresql://nobody@127.0.0.1:1/nothing")
    assert manage.main(["migrate"]) == 1
    err = capsys.readouterr().err
    assert "Traceback" not in err and "refused" in err.lower()


def _new_key() -> str:
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode()


def _instance_with_a_secret(database_url, tmp_path, key: str) -> None:
    """An instance set up with `key`: its id is recorded, one secret is stored with it, and
    one plain setting."""
    upgrade_to_head(database_url)
    db = Database(database_url)
    instance_settings.check_encryption_key(db, key, tmp_path / "old_encryption_key")
    with db.session() as session:
        instance_settings.set_secret(session, "smtp_password", "hunter2-long", SecretBox(key))
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
    db.dispose()


def _settings_rows(database_url) -> dict[str, tuple[str, bool]]:
    db = Database(database_url)
    with db.session() as session:
        rows = {row.key: (row.value, row.is_secret) for row in session.scalars(select(Setting))}
    db.dispose()
    return rows


def _audit_actions(database_url) -> list[str]:
    db = Database(database_url)
    with db.session() as session:
        actions = list(session.scalars(select(AuditEvent.action)))
    db.dispose()
    return actions


def test_forget_encryption_key_refuses_without_discard_secrets(env, monkeypatch, tmp_path, capsys):
    old, configured = _new_key(), _new_key()
    _instance_with_a_secret(env, tmp_path, old)
    before = _settings_rows(env)
    monkeypatch.setenv("FLOWYARD_ENCRYPTION_KEY", configured)
    assert manage.main(["forget-encryption-key"]) == 1
    err = capsys.readouterr().err
    assert "--discard-secrets" in err and "1 encrypted value" in err
    assert SecretBox.key_id(old) in err and SecretBox.key_id(configured) in err
    assert "FLOWYARD_ENCRYPTION_KEY" in err  # where the configured key came from
    assert len(err.strip().splitlines()) == 1 and "Traceback" not in err
    assert _settings_rows(env) == before
    assert "settings.encryption_key_forgotten" not in _audit_actions(env)


def test_forget_encryption_key_discards_secrets_and_records_the_configured_key(env, monkeypatch, tmp_path, capsys):
    old, configured = _new_key(), _new_key()
    _instance_with_a_secret(env, tmp_path, old)
    monkeypatch.setenv("FLOWYARD_ENCRYPTION_KEY", configured)
    assert manage.main(["forget-encryption-key", "--discard-secrets"]) == 0
    out = capsys.readouterr().out
    assert "1 encrypted value" in out and SecretBox.key_id(configured) in out
    assert _settings_rows(env) == {
        instance_settings.ENCRYPTION_KEY_ID_KEY: (SecretBox.key_id(configured), False),
        instance_settings.DEFAULT_LANGUAGE_KEY: ("cs", False),  # plain settings stay
    }
    db = Database(env)
    with db.session() as session:
        event = session.scalar(select(AuditEvent).where(AuditEvent.action == "settings.encryption_key_forgotten"))
        assert event.details == {"from_id": SecretBox.key_id(old), "to_id": SecretBox.key_id(configured),
                                 "discarded": 1}
    instance_settings.check_encryption_key(db, configured, tmp_path / "encryption_key")  # the server starts
    db.dispose()
    assert "settings.encryption_key_replaced" not in _audit_actions(env)


@pytest.mark.parametrize("flag", [[], ["--discard-secrets"]], ids=["plain", "discard-secrets"])
def test_forget_encryption_key_keeps_what_the_configured_key_can_decrypt(env, monkeypatch, tmp_path, capsys, flag):
    key = _new_key()
    _instance_with_a_secret(env, tmp_path, key)
    before = _settings_rows(env)
    monkeypatch.setenv("FLOWYARD_ENCRYPTION_KEY", key)
    assert manage.main(["forget-encryption-key", *flag]) == 0
    assert "nothing to forget" in capsys.readouterr().out.lower()
    assert _settings_rows(env) == before
    assert "settings.encryption_key_forgotten" not in _audit_actions(env)


def test_forget_encryption_key_without_encrypted_values_needs_no_flag(env, monkeypatch, tmp_path, capsys):
    """Nothing would be lost: the server takes the configured key over by itself."""
    upgrade_to_head(env)
    db = Database(env)
    instance_settings.check_encryption_key(db, _new_key(), tmp_path / "old_encryption_key")
    db.dispose()
    before = _settings_rows(env)
    assert manage.main(["forget-encryption-key"]) == 0
    assert "next start" in capsys.readouterr().out
    assert _settings_rows(env) == before


def test_forget_encryption_key_on_an_empty_database(env, capsys):
    assert manage.main(["forget-encryption-key", "--discard-secrets"]) == 0
    assert "Nothing was changed" in capsys.readouterr().out


def test_ctrl_c_while_forgetting_the_encryption_key(env, monkeypatch, tmp_path, capsys):
    old = _new_key()
    _instance_with_a_secret(env, tmp_path, old)
    before = _settings_rows(env)

    def interrupted(*_args, **_kwargs):  # Ctrl-C after the deletes, before the commit
        raise KeyboardInterrupt

    monkeypatch.setattr(instance_settings.audit, "record", interrupted)
    try:
        code = manage.main(["forget-encryption-key", "--discard-secrets"])
    except KeyboardInterrupt:
        pytest.fail("KeyboardInterrupt escaped manage.main (the user sees a traceback)")
    err = capsys.readouterr().err
    assert code == 130 and err.strip() == "Interrupted."
    assert _settings_rows(env) == before


# --- managing accounts (flowyard.users_admin as the system: R1 does not limit it, R2 does) ---------

def _accounts(env, monkeypatch) -> dict[str, int]:
    """The first admin (from create-admin), Mia (member), Dee (from LDAP) and Finance, whose only owner
    is Mia; {key: id}."""
    from flowyard import projects
    from flowyard.models import Project, ProjectMember

    _create_owner(monkeypatch)
    db = Database(env)
    with db.session() as session:
        owner = session.scalar(select(User))
        mia = User(email="mia@example.com", name="Mia", password_hash=accounts.hash_password("mias-password-1"))
        dee = User(email="dee@example.com", name="Dee", auth_source="ldap")
        session.add_all([mia, dee])
        session.flush()
        for user in (mia, dee):
            projects.ensure_personal_project(session, user)
        finance = Project(kind="team", owner_user_id=mia.id, name="Finance", name_key="finance")
        session.add(finance)
        session.flush()
        session.add(ProjectMember(project_id=finance.id, user_id=mia.id, role="owner"))
        ids = {"owner": owner.id, "mia": mia.id, "dee": dee.id, "finance": finance.id}
    db.dispose()
    return ids


def _sessions_of(env, user_id: int, count: int = 0) -> int:
    """Open `count` more sessions of the user; return how many it has."""
    db = Database(env)
    with db.session() as session:
        for _ in range(count):
            web_sessions.create_session(session, session.get(User, user_id), max_age=timedelta(hours=1))
    with db.session() as session:
        number = len(list(session.scalars(select(UserSession).where(UserSession.user_id == user_id))))
    db.dispose()
    return number


def _account(env, user_id: int) -> User | None:
    db = Database(env)
    with db.session() as session:
        user = session.get(User, user_id)
    db.dispose()
    return user


def _events(env) -> list[tuple]:
    db = Database(env)
    with db.session() as session:
        events = [(event.action, event.actor_id, event.actor_email, event.target_id)
                  for event in session.scalars(select(AuditEvent).order_by(AuditEvent.id))]
    db.dispose()
    return events


def test_users_lists_the_accounts(env, monkeypatch, capsys):
    ids = _accounts(env, monkeypatch)
    db = Database(env)
    with db.session() as session:
        session.get(User, ids["dee"]).disabled = True
    db.dispose()
    capsys.readouterr()
    assert manage.main(["users"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["ID", "EMAIL", "NAME", "ROLE", "SOURCE", "STATE", "LAST", "SIGN-IN"]
    assert [line.split()[:6] for line in lines[1:]] == [
        [str(ids["dee"]), "dee@example.com", "Dee", "member", "ldap", "disabled"],
        [str(ids["mia"]), "mia@example.com", "Mia", "member", "local", "active"],
        [str(ids["owner"]), "owner@example.com", "Olivia", "admin", "local", "active"],
    ]
    assert all(line.split()[-1] == "never" for line in lines[1:])


def test_users_on_an_empty_instance(env, capsys):
    assert manage.main(["users"]) == 0
    assert "No accounts yet" in capsys.readouterr().out


def test_disable_and_enable(env, monkeypatch, capsys):
    ids = _accounts(env, monkeypatch)
    _sessions_of(env, ids["mia"], 2)
    capsys.readouterr()
    assert manage.main(["disable", "--email", "MIA@example.com"]) == 0
    out = capsys.readouterr().out
    assert "mia@example.com disabled; 2 session(s) ended." in out
    assert ("These team projects have no owner now: Finance. An admin of the instance adds one in each "
            "project's Permissions.") in out
    assert _account(env, ids["mia"]).disabled and _sessions_of(env, ids["mia"]) == 0
    assert manage.main(["disable", "--email", "mia@example.com"]) == 0
    assert "mia@example.com is disabled already; nothing was changed." in capsys.readouterr().out
    assert manage.main(["enable", "--email", "mia@example.com"]) == 0
    assert "mia@example.com enabled." in capsys.readouterr().out
    assert manage.main(["enable", "--email", "mia@example.com"]) == 0
    assert "mia@example.com is enabled already; nothing was changed." in capsys.readouterr().out
    assert not _account(env, ids["mia"]).disabled
    mine = [event for event in _events(env) if event[0] in ("user.disabled", "user.enabled", "project.member_added")]
    assert mine == [("user.disabled", None, "manage.py", str(ids["mia"])),  # nobody takes Finance over (P2)
                    ("user.enabled", None, "manage.py", str(ids["mia"]))]


@pytest.mark.parametrize("command", [["disable", "--email", "owner@example.com"],
                                     ["set-role", "--email", "owner@example.com", "--role", "member"]])
def test_the_last_local_admin_stays(env, monkeypatch, capsys, command):
    ids = _accounts(env, monkeypatch)
    before = _events(env)
    capsys.readouterr()
    assert manage.main(command) == 1
    err = capsys.readouterr().err
    assert err.strip() == ("The instance must keep at least one active local admin with a password. "
                           "Nothing was changed.")
    owner = _account(env, ids["owner"])
    assert owner.instance_role == "admin" and not owner.disabled
    assert _events(env) == before


def test_set_role(env, monkeypatch, capsys):
    ids = _accounts(env, monkeypatch)
    _sessions_of(env, ids["mia"], 1)
    capsys.readouterr()
    assert manage.main(["set-role", "--email", "mia@example.com", "--role", "admin"]) == 0
    assert "mia@example.com is now admin; 1 session(s) ended." in capsys.readouterr().out
    assert manage.main(["set-role", "--email", "mia@example.com", "--role", "admin"]) == 0
    assert "mia@example.com is admin already; nothing was changed." in capsys.readouterr().out
    assert manage.main(["set-role", "--email", "owner@example.com", "--role", "member"]) == 0  # Mia stays
    assert _account(env, ids["owner"]).instance_role == "member"
    assert ("user.role_changed", None, "manage.py", str(ids["mia"])) in _events(env)


def test_set_role_of_an_account_whose_directory_decides_it(env, monkeypatch, capsys):
    """It ended in a traceback."""
    ids = _accounts(env, monkeypatch)
    db = Database(env)
    with db.session() as session:
        session.get(User, ids["mia"]).auth_source = "ldap"
        session.add(Setting(key="ldap.mappings", value='[{"group": "cn=admins,dc=x", "role": "admin"}]'))
    db.dispose()
    capsys.readouterr()
    assert manage.main(["set-role", "--email", "mia@example.com", "--role", "admin"]) == 1
    assert capsys.readouterr().err.strip() == "The directory decides this account's role."
    assert _account(env, ids["mia"]).instance_role == "member"


def test_set_role_knows_no_owner_of_the_instance(env, monkeypatch, capsys):
    """W1: "owner" is a role in a project or a workflow only."""
    _accounts(env, monkeypatch)
    with pytest.raises(SystemExit) as error:
        manage.main(["set-role", "--email", "dee@example.com", "--role", "owner"])
    assert error.value.code == 2 and "invalid choice: 'owner'" in capsys.readouterr().err


def test_set_role_knows_the_roles(env, monkeypatch, capsys):
    _accounts(env, monkeypatch)
    with pytest.raises(SystemExit) as error:
        manage.main(["set-role", "--email", "mia@example.com", "--role", "boss"])
    assert error.value.code == 2
    assert "argument --role: invalid choice: 'boss'" in capsys.readouterr().err


def test_revoke_sessions(env, monkeypatch, capsys):
    ids = _accounts(env, monkeypatch)
    _sessions_of(env, ids["mia"], 3)
    capsys.readouterr()
    assert manage.main(["revoke-sessions", "--email", "mia@example.com"]) == 0
    assert "3 session(s) of mia@example.com ended." in capsys.readouterr().out
    assert _sessions_of(env, ids["mia"]) == 0
    assert ("user.sessions_revoked", None, "manage.py", str(ids["mia"])) in _events(env)
    assert manage.main(["revoke-sessions", "--email", "mia@example.com"]) == 0
    assert "0 session(s) of mia@example.com ended." in capsys.readouterr().out


@pytest.mark.parametrize("command", [["disable"], ["enable"], ["set-role", "--role", "admin"], ["revoke-sessions"]])
def test_account_commands_with_an_unknown_email(env, monkeypatch, capsys, command):
    _accounts(env, monkeypatch)
    capsys.readouterr()
    assert manage.main([command[0], "--email", "Nobody@example.com", *command[1:]]) == 1
    err = capsys.readouterr().err
    assert err.strip() == "No account with the email nobody@example.com." and "Traceback" not in err


def test_enable_local_login_turns_local_sign_in_back_on(env, monkeypatch, capsys):
    """Design of sign-in through LDAP and OpenID Connect, S7 and Review Focus 5: when the provider is
    down and local sign-in is off, the command line turns it back on, audited."""
    from flowyard.auth import settings as sign_in

    _accounts(env, monkeypatch)
    database = Database(env)
    try:
        with database.session() as session:  # another way on first: the last one cannot go off
            sign_in.save_ldap(session, users_admin_system(), {"enabled": True, "base_dn": "dc=example,dc=org"},
                              box=SecretBox(Fernet.generate_key().decode()), ip=None, demo=True)
            sign_in.set_local_enabled(session, users_admin_system(), False, ip=None)
    finally:
        database.dispose()
    capsys.readouterr()
    assert manage.main(["enable-local-login"]) == 0
    assert "Sign-in with local passwords is on again." in capsys.readouterr().out
    assert manage.main(["enable-local-login"]) == 0
    assert "Sign-in with local passwords is on already; nothing was changed." in capsys.readouterr().out
    database = Database(env)
    try:
        with database.session() as session:
            assert instance_settings.local_sign_in_enabled(session)
            events = session.scalars(select(AuditEvent).where(AuditEvent.action == "auth.settings_changed")).all()
            assert [(event.details["from"], event.details["to"]) for event in events
                    if event.details["changed"] == ["local_enabled"]] == [
                ({"local_enabled": True}, {"local_enabled": False}), ({"local_enabled": False}, {"local_enabled": True})]
    finally:
        database.dispose()


def users_admin_system():
    from flowyard import users_admin

    return users_admin.SYSTEM


def test_manage_says_to_choose_the_database_first(monkeypatch, tmp_path, capsys):
    """Plan 27: with no database chosen, a command says how to choose one instead of making SQLite."""
    monkeypatch.setenv("FLOWYARD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("FLOWYARD_DATABASE_URL", raising=False)
    assert manage.main(["migrate"]) == 1
    assert "Choose the database first: open Flowyard in a browser, or set FLOWYARD_DATABASE_URL." in capsys.readouterr().err
    assert not (tmp_path / "data" / "flowyard.db").exists()
