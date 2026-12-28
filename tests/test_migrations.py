# SPDX-License-Identifier: AGPL-3.0-or-later
"""Alembic migrations: upgrade on both databases, models in sync, newer databases refused,
concurrent and failed upgrades."""
import errno
import fcntl
import functools
import logging
import os
import json
import re
import select
import shutil
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Boolean, DateTime, bindparam, inspect, text

pytestmark = pytest.mark.empty_database  # they migrate an empty database themselves (the owner, 7. 12.)

from flowyard import dbmigrate
from flowyard.db import make_engine
from flowyard.dbmigrate import (
    DatabaseTooNew,
    current_revision,
    head_revision,
    upgrade_to_head,
)
from flowyard.models import Base

REPO_ROOT = Path(__file__).resolve().parent.parent

# A separate process that migrates the database given as its argument; it says "ready" once
# its imports are done, so the test knows the migration itself is next.
MIGRATING_PROCESS = """
import sys
from flowyard.dbmigrate import upgrade_to_head
print("ready", flush=True)
upgrade_to_head(sys.argv[1])
"""

# A migration that creates two tables and then fails, as a crash in the middle would.
FAILING_MIGRATION = """
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("first_table", sa.Column("id", sa.Integer, primary_key=True))
    op.create_table("second_table", sa.Column("id", sa.Integer, primary_key=True))
    raise RuntimeError("migration step fails")
"""


# Steps after the real 0001, for a script directory of the test's own (migration_scripts).
REBUILD_USERS = """
import sqlalchemy as sa
from alembic import op

revision = "test_rebuild"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    # On SQLite a batch rebuild creates a new table, copies the rows, drops the old table.
    with op.batch_alter_table("users", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("nickname", sa.String(50), nullable=True))
"""

DANGLING_REFERENCE = """
from alembic import op

revision = "test_dangling"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("DELETE FROM users")  # forgets user_sessions, whose rows now point nowhere
"""

def test_fresh_database_has_no_revision(database_url):
    assert current_revision(database_url) is None


def test_upgrade_creates_tables(database_url):
    upgrade_to_head(database_url)
    engine = make_engine(database_url)
    names = set(inspect(engine).get_table_names())
    engine.dispose()
    assert {"users", "user_sessions", "settings", "audit_events", "alembic_version"} <= names


def test_upgrade_twice_is_noop(database_url):
    upgrade_to_head(database_url)
    upgrade_to_head(database_url)
    assert current_revision(database_url) == head_revision()


def test_upgrade_reports_revisions(database_url):
    assert upgrade_to_head(database_url) == (None, head_revision())
    assert upgrade_to_head(database_url) == (head_revision(), head_revision())


def test_models_match_migrations(database_url):
    upgrade_to_head(database_url)
    engine = make_engine(database_url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()
    assert diff == []


def test_database_too_new(database_url):
    upgrade_to_head(database_url)
    engine = make_engine(database_url)
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'ffffffffffff'"))
    engine.dispose()
    with pytest.raises(DatabaseTooNew) as err:
        upgrade_to_head(database_url)
    assert "newer" in str(err.value)


def test_concurrent_upgrade_on_postgres(database_url):
    if not database_url.startswith("postgresql"):
        pytest.skip("PostgreSQL only: SQLite installs run one process")
    errors = []

    def run():
        try:
            upgrade_to_head(database_url)
        except Exception as error:  # noqa: BLE001 - the test collects any failure
            errors.append(error)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert errors == []
    assert current_revision(database_url) == head_revision()


def _line_within(stream, seconds):
    """The next line from a subprocess's pipe, or None when none comes in time (never hangs)."""
    if not select.select([stream], [], [], seconds)[0]:
        return None
    return stream.readline().rstrip("\n")


def test_second_migration_waits_for_the_lock_on_sqlite(database_url):
    """run.py and manage.py are separate processes, and both migrate. While one holds the
    migration lock of a SQLite file (here the test holds it), another one says once that it
    waits, waits, and migrates when the lock is free."""
    if not database_url.startswith("sqlite"):
        pytest.skip("SQLite only: PostgreSQL has test_concurrent_upgrade_on_postgres")
    lock_path = dbmigrate.migration_lock_path(database_url)
    lock = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    process = None
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        process = subprocess.Popen([sys.executable, "-c", MIGRATING_PROCESS, database_url], cwd=REPO_ROOT,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert process.stdout.readline().strip() == "ready"
        time.sleep(0.5)  # a migration that did not wait would be done by now
        assert process.poll() is None, process.communicate()[1]
        assert _line_within(process.stderr, 10) == f"Waiting for another migration to finish (lock {lock_path})"
        assert current_revision(database_url) is None
        engine = make_engine(database_url)
        assert inspect(engine).get_table_names() == []
        engine.dispose()
        fcntl.flock(lock, fcntl.LOCK_UN)
        _, errors = process.communicate(timeout=60)
        assert process.returncode == 0, errors
        assert errors == ""  # the waiting line was all
        assert current_revision(database_url) == head_revision()
    finally:
        if process is not None and process.poll() is None:
            process.kill()  # before the lock goes: a stray migration must not start
            process.communicate()
        os.close(lock)


@pytest.mark.parametrize("error", [errno.ENOLCK, errno.EOPNOTSUPP])
def test_migration_goes_on_without_a_lock_the_filesystem_refuses(database_url, monkeypatch, caplog, error):
    """Some network and FUSE filesystems refuse flock(); migrating must not end in a traceback."""
    if not database_url.startswith("sqlite"):
        pytest.skip("SQLite only: PostgreSQL uses an advisory lock")

    def refuse(_descriptor, _operation):
        raise OSError(error, os.strerror(error))

    monkeypatch.setattr(dbmigrate, "fcntl", SimpleNamespace(LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB, flock=refuse))
    with caplog.at_level(logging.WARNING, logger="flowyard.dbmigrate"):
        upgrade_to_head(database_url)
    assert current_revision(database_url) == head_revision()
    (warning,) = [record for record in caplog.records if record.name == "flowyard.dbmigrate"]
    assert warning.levelno == logging.WARNING
    assert str(dbmigrate.migration_lock_path(database_url)) in warning.getMessage()
    assert os.strerror(error) in warning.getMessage()


def test_failed_migration_leaves_no_tables(database_url, tmp_path, monkeypatch):
    """A migration step runs in one transaction: when it fails, its tables are gone too, and
    the next start migrates the database as if nothing had happened."""
    scripts = tmp_path / "migrations"
    (scripts / "versions").mkdir(parents=True)
    shutil.copy(dbmigrate.MIGRATIONS_DIR / "env.py", scripts / "env.py")
    (scripts / "versions" / "0001_failing.py").write_text(FAILING_MIGRATION, encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(dbmigrate, "MIGRATIONS_DIR", scripts)
        with pytest.raises(RuntimeError, match="migration step fails"):
            upgrade_to_head(database_url)
    engine = make_engine(database_url)
    names = inspect(engine).get_table_names()
    engine.dispose()
    assert names == []
    upgrade_to_head(database_url)
    assert current_revision(database_url) == head_revision()


@pytest.fixture
def migration_scripts(tmp_path, monkeypatch):
    """A script directory of the test's own with env.py and the real 0001; the test adds steps
    to the returned versions folder."""
    scripts = tmp_path / "migrations"
    (scripts / "versions").mkdir(parents=True)
    shutil.copy(dbmigrate.MIGRATIONS_DIR / "env.py", scripts / "env.py")
    shutil.copy(dbmigrate.MIGRATIONS_DIR / "versions" / "0001_foundation.py", scripts / "versions")
    monkeypatch.setattr(dbmigrate, "MIGRATIONS_DIR", scripts)
    return scripts / "versions"


def _user_with_a_session(database_url):
    """One user and one session of theirs, in plain SQL: the schema is 0001's, not the models'."""
    types = (bindparam("now", type_=DateTime(timezone=True)), bindparam("no", type_=Boolean()))
    values = {"now": datetime.now(UTC), "no": False}
    engine = make_engine(database_url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, email, name, instance_role, disabled, auth_source, created_at) "
                          "VALUES (1, 'owner@example.com', 'Olivia', 'owner', :no, 'local', :now)").bindparams(*types),
                     values)
        conn.execute(text("INSERT INTO user_sessions (id, token_hash, user_id, created_at, last_seen_at, expires_at, "
                          "mfa_passed) VALUES ('s1', 'h1', 1, :now, :now, :now, :no)").bindparams(*types), values)
    engine.dispose()


def _count(database_url, table):
    engine = make_engine(database_url)
    with engine.connect() as conn:
        count = conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
    engine.dispose()
    return count


def test_rebuilding_a_parent_table_keeps_the_rows_that_refer_to_it(database_url, migration_scripts):
    """With foreign keys on, the DROP TABLE of a batch rebuild of users would delete every
    user_sessions row (ON DELETE CASCADE)."""
    if not database_url.startswith("sqlite"):
        pytest.skip("SQLite only: PostgreSQL alters tables in place")
    upgrade_to_head(database_url)
    _user_with_a_session(database_url)
    (migration_scripts / "test_rebuild.py").write_text(REBUILD_USERS, encoding="utf-8")
    upgrade_to_head(database_url)
    assert current_revision(database_url) == "test_rebuild"
    assert _count(database_url, "user_sessions") == 1
    engine = make_engine(database_url)
    assert "nickname" in {column["name"] for column in inspect(engine).get_columns("users")}
    engine.dispose()


def test_step_leaving_a_dangling_reference_fails_and_is_rolled_back(database_url, migration_scripts):
    if not database_url.startswith("sqlite"):
        pytest.skip("SQLite only: PostgreSQL always checks foreign keys")
    upgrade_to_head(database_url)
    _user_with_a_session(database_url)
    (migration_scripts / "test_dangling.py").write_text(DANGLING_REFERENCE, encoding="utf-8")
    with pytest.raises(RuntimeError, match="test_dangling.*user_sessions"):
        upgrade_to_head(database_url)
    assert current_revision(database_url) == "0001"
    assert (_count(database_url, "users"), _count(database_url, "user_sessions")) == (1, 1)


def _migrate(database_url, step, revision):
    """alembic upgrade or downgrade (`step`) to `revision`, on the engine and in the way the
    server migrates (dbmigrate.migration_engine, one connection, committed at the end)."""
    engine = dbmigrate.migration_engine(database_url)
    try:
        with engine.connect() as conn:
            config = Config()
            config.set_main_option("script_location", str(dbmigrate.MIGRATIONS_DIR))
            config.attributes["connection"] = conn
            step(config, revision)
            conn.commit()
    finally:
        engine.dispose()


def _user_columns(database_url):
    engine = make_engine(database_url)
    columns = {column["name"]: column for column in inspect(engine).get_columns("users")}
    engine.dispose()
    return columns


def _users(database_url):
    engine = make_engine(database_url)
    with engine.connect() as conn:
        rows = [tuple(row) for row in conn.execute(text("SELECT id, email, name, instance_role FROM users"))]
    engine.dispose()
    return rows


def test_0002_adds_the_theme_column_to_a_new_database(database_url):
    upgrade_to_head(database_url)
    theme = _user_columns(database_url)["theme"]
    assert theme["nullable"] is True
    assert theme["type"].length == 10


def test_0002_keeps_the_users_of_a_0001_database_without_a_theme(database_url):
    _migrate(database_url, command.upgrade, "0001")
    assert "theme" not in _user_columns(database_url)
    _user_with_a_session(database_url)
    _migrate(database_url, command.upgrade, "0002")
    assert current_revision(database_url) == "0002"
    assert _users(database_url) == [(1, "owner@example.com", "Olivia", "owner")]
    assert _count(database_url, "user_sessions") == 1
    engine = make_engine(database_url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT theme FROM users")).scalar_one() is None  # dark
    engine.dispose()


def test_0002_downgrade_drops_the_theme_column_and_keeps_the_users(database_url):
    _migrate(database_url, command.upgrade, "0001")
    _user_with_a_session(database_url)
    _migrate(database_url, command.upgrade, "0002")
    engine = make_engine(database_url)
    with engine.begin() as conn:
        conn.execute(text("UPDATE users SET theme = 'light'"))
    engine.dispose()
    _migrate(database_url, command.downgrade, "0001")
    assert current_revision(database_url) == "0001"
    assert "theme" not in _user_columns(database_url)
    assert _users(database_url) == [(1, "owner@example.com", "Olivia", "owner")]
    assert _count(database_url, "user_sessions") == 1


PROJECT_TABLES = {"projects", "project_members", "workflows", "workflow_versions", "tags", "workflow_tags"}


def _table_names(database_url):
    engine = make_engine(database_url)
    names = set(inspect(engine).get_table_names())
    engine.dispose()
    return names


def _add_users(database_url, names):
    """Users in plain SQL, as a 0002 database holds them."""
    types = (bindparam("now", type_=DateTime(timezone=True)), bindparam("no", type_=Boolean()))
    engine = make_engine(database_url)
    with engine.begin() as conn:
        for number, name in enumerate(names, start=1):
            conn.execute(text("INSERT INTO users (id, email, name, instance_role, disabled, auth_source, created_at) "
                              "VALUES (:id, :email, :name, 'member', :no, 'local', :now)").bindparams(*types),
                         {"id": number, "email": f"{name.lower()}@example.com", "name": name,
                          "now": datetime.now(UTC), "no": False})
    engine.dispose()


def _projects(database_url):
    engine = make_engine(database_url)
    with engine.connect() as conn:
        rows = [tuple(row) for row in conn.execute(text(
            "SELECT kind, owner_user_id, name, name_key, color, description FROM projects ORDER BY owner_user_id"))]
        stamped = conn.execute(text("SELECT COUNT(*) FROM projects WHERE created_at IS NOT NULL "
                                    "AND updated_at IS NOT NULL")).scalar()
    engine.dispose()
    return rows, stamped


def test_migration_0003_from_empty_and_with_users(database_url):
    _migrate(database_url, command.upgrade, "0003")
    assert PROJECT_TABLES <= _table_names(database_url)
    assert _projects(database_url) == ([], 0)
    _migrate(database_url, command.downgrade, "0002")
    _add_users(database_url, ["Olivia", "Ann", "Bob"])
    _migrate(database_url, command.upgrade, "0003")
    assert current_revision(database_url) == "0003"
    assert _projects(database_url) == ([("personal", 1, "", "", "grey", ""), ("personal", 2, "", "", "grey", ""),
                                        ("personal", 3, "", "", "grey", "")], 3)
    _migrate(database_url, command.downgrade, "0002")
    assert current_revision(database_url) == "0002"
    assert not PROJECT_TABLES & _table_names(database_url)
    assert [name for _id, _email, name, _role in _users(database_url)] == ["Olivia", "Ann", "Bob"]


def test_0003_downgrade_drops_the_tables_with_their_rows(database_url):
    _migrate(database_url, command.upgrade, "0002")
    _add_users(database_url, ["Olivia"])
    _migrate(database_url, command.upgrade, "0003")
    engine = make_engine(database_url)
    with engine.begin() as conn:
        project_id = conn.execute(text("SELECT id FROM projects")).scalar_one()
        now = bindparam("now", type_=DateTime(timezone=True))
        no = bindparam("no", type_=Boolean())
        conn.execute(text("INSERT INTO workflows (id, project_id, name, name_key, description, uat_active, "
                          "production_active, created_at, updated_at) VALUES (1, :project, 'Orders', 'orders', '', "
                          ":no, :no, :now, :now)").bindparams(now, no),
                     {"project": project_id, "now": datetime.now(UTC), "no": False})
        conn.execute(text("INSERT INTO workflow_versions (id, workflow_id, number, definition, saved_at) "
                          "VALUES (1, 1, 1, '{}', :now)").bindparams(now), {"now": datetime.now(UTC)})
        conn.execute(text("UPDATE workflows SET uat_version_id = 1"))
        conn.execute(text("INSERT INTO tags (id, name, name_key) VALUES (1, 'slack', 'slack')"))
        conn.execute(text("INSERT INTO workflow_tags (workflow_id, tag_id) VALUES (1, 1)"))
    engine.dispose()
    _migrate(database_url, command.downgrade, "0002")
    assert not PROJECT_TABLES & _table_names(database_url)
    _migrate(database_url, command.upgrade, "0003")  # and back again: one fresh personal project
    assert _projects(database_url) == ([("personal", 1, "", "", "grey", "")], 1)


USERS_API_TABLES = {"groups", "group_members", "api_keys", "api_requests"}
# The tables 0004 changes, and the columns it adds to them.
NEW_COLUMNS = {"project_members": {"id", "group_id"}, "users": {"api_keys_override"}}


def _execute(database_url, statement, values=None):
    """Run one SQL statement (timestamps and booleans bound as such); returns the rows of a SELECT."""
    types = (bindparam("now", type_=DateTime(timezone=True)), bindparam("no", type_=Boolean()))
    clause = text(statement)
    clause = clause.bindparams(*[param for param in types if re.search(rf":{param.key}\b", statement)])
    engine = make_engine(database_url)
    with engine.begin() as conn:
        result = conn.execute(clause, {"now": datetime.now(UTC), "no": False, **(values or {})})
        rows = [tuple(row) for row in result] if result.returns_rows else None
    engine.dispose()
    return rows


def _team_with_members_and_a_workflow(database_url):
    """At 0003: users 1-3, team project 10 with Olivia (owner) and Ann (editor), a workflow with
    a version and an audit event, in plain SQL."""
    _add_users(database_url, ["Olivia", "Ann", "Bob"])
    _execute(database_url, "INSERT INTO projects (id, kind, owner_user_id, name, name_key, color, description, "
                           "created_at, updated_at) VALUES (10, 'team', 1, 'Marketing', 'marketing', 'blue', '', "
                           ":now, :now)")
    for user_id, role in ((1, "owner"), (2, "editor")):
        _execute(database_url, "INSERT INTO project_members (project_id, user_id, role, added_at) "
                               "VALUES (10, :user, :role, :now)", {"user": user_id, "role": role})
    _execute(database_url, "INSERT INTO workflows (id, project_id, name, name_key, description, uat_active, "
                           "production_active, created_by, updated_by, created_at, updated_at) VALUES "
                           "(1, 10, 'Orders', 'orders', '', :no, :no, 1, 2, :now, :now)")
    _execute(database_url, "INSERT INTO workflow_versions (id, workflow_id, number, definition, saved_by, saved_at) "
                           "VALUES (1, 1, 1, '{}', 2, :now)")
    _execute(database_url, "INSERT INTO audit_events (at, actor_id, action, details) "
                           "VALUES (:now, 1, 'workflow.created', '{}')")


def _members(database_url):
    return _execute(database_url, "SELECT project_id, user_id, role FROM project_members ORDER BY project_id, user_id")


def _shape(database_url, table):
    """What the database says about a table: columns, keys, indexes and checks, in an order
    that does not depend on how the table was built."""
    engine = make_engine(database_url)
    found = inspect(engine)
    shape = {
        "columns": sorted((c["name"], str(c["type"]), c["nullable"]) for c in found.get_columns(table)),
        "primary_key": found.get_pk_constraint(table),
        "foreign_keys": sorted((fk["name"], tuple(fk["constrained_columns"]), fk["referred_table"],
                                fk["options"].get("ondelete")) for fk in found.get_foreign_keys(table)),
        "indexes": sorted((index["name"], tuple(index["column_names"]), bool(index["unique"]))
                          for index in found.get_indexes(table)),
        "unique": sorted((u["name"], tuple(u["column_names"])) for u in found.get_unique_constraints(table)),
        "checks": sorted((c["name"], c["sqltext"]) for c in found.get_check_constraints(table)),
    }
    engine.dispose()
    return shape


def _schema_diff(database_url):
    engine = make_engine(database_url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()
    return diff


def test_migration_0004_from_empty(database_url):
    _migrate(database_url, command.upgrade, "0004")
    assert USERS_API_TABLES <= _table_names(database_url)
    for table, columns in NEW_COLUMNS.items():
        assert columns <= {name for name, _type, _nullable in _shape(database_url, table)["columns"]}
    # Keys only read, so nothing records a key as the one that changed something.
    for table in ("workflows", "workflow_versions", "audit_events"):
        assert not [name for name, _type, _nullable in _shape(database_url, table)["columns"] if name.endswith("_key")
                    and name != "name_key"]
    members = _shape(database_url, "project_members")
    assert members["primary_key"]["constrained_columns"] == ["id"]
    assert [(name, nullable) for name, _type, nullable in members["columns"]] == \
        [("added_at", False), ("group_id", True), ("id", False), ("project_id", False), ("role", False),
         ("user_id", True)]
    assert members["unique"] == [("uq_project_members_project_id_group_id", ("project_id", "group_id")),
                                 ("uq_project_members_project_id_user_id", ("project_id", "user_id"))]
    assert _shape(database_url, "api_requests")["indexes"] == [
        ("ix_api_requests_at", ("at",), False), ("ix_api_requests_key_id_at", ("key_id", "at"), False),
        ("ix_api_requests_owner_id", ("owner_id",), False)]


def test_0004_keeps_the_members_of_a_0003_database(database_url):
    _migrate(database_url, command.upgrade, "0003")
    _team_with_members_and_a_workflow(database_url)
    _migrate(database_url, command.upgrade, "0004")
    assert current_revision(database_url) == "0004"
    rows = _execute(database_url, "SELECT id, project_id, user_id, group_id, role FROM project_members ORDER BY user_id")
    assert [row[1:] for row in rows] == [(10, 1, None, "owner"), (10, 2, None, "editor")]
    old_ids = {row[0] for row in rows}
    assert None not in old_ids and len(old_ids) == 2
    # A new member gets an id of its own (on PostgreSQL the sequence is past the old rows).
    _execute(database_url, "INSERT INTO project_members (project_id, user_id, role, added_at) "
                           "VALUES (10, 3, 'viewer', :now)")
    (new_id,) = _execute(database_url, "SELECT id FROM project_members WHERE user_id = 3")[0]
    assert new_id not in old_ids
    assert _execute(database_url, "SELECT project_id, created_by, updated_by FROM workflows") == [(10, 1, 2)]
    assert _execute(database_url, "SELECT saved_by FROM workflow_versions") == [(2,)]
    assert _execute(database_url, "SELECT actor_id FROM audit_events") == [(1,)]
    assert _execute(database_url, "SELECT COUNT(*) FROM users WHERE api_keys_override IS NULL") == [(3,)]
    upgrade_to_head(database_url)  # the later migrations go on from what 0004 left
    assert _schema_diff(database_url) == []


def test_0004_downgrade_keeps_the_direct_members_and_restores_0003(database_url):
    _migrate(database_url, command.upgrade, "0003")
    before = {table: _shape(database_url, table) for table in NEW_COLUMNS}
    _team_with_members_and_a_workflow(database_url)
    _migrate(database_url, command.upgrade, "0004")
    # Everything 0004 adds holds something before it goes again.
    _execute(database_url, "INSERT INTO groups (id, name, name_key, description, may_have_api_keys, created_at, "
                           "updated_at) VALUES (1, 'Support', 'support', '', :no, :now, :now)")
    _execute(database_url, "INSERT INTO group_members (group_id, user_id) VALUES (1, 3)")
    _execute(database_url, "INSERT INTO project_members (project_id, group_id, role, added_at) "
                           "VALUES (10, 1, 'viewer', :now)")
    _execute(database_url, "INSERT INTO api_keys (id, kind, user_id, created_by, name, token_hash, preview, scopes, "
                           "created_at) VALUES (1, 'personal', 2, 2, 'Laptop', :hash, 'abc123', '[\"*\"]', :now)",
             {"hash": "f" * 64})
    _execute(database_url, "INSERT INTO api_requests (at, key_id, key_name, owner_id, method, path, status, "
                           "client_ip, duration_ms) VALUES (:now, 1, 'Laptop', 2, 'GET', '/api/v1/me', 200, "
                           "'10.0.0.2', 3)")
    _execute(database_url, "UPDATE users SET api_keys_override = 'deny' WHERE id = 3")
    _migrate(database_url, command.downgrade, "0003")
    assert current_revision(database_url) == "0003"
    assert not USERS_API_TABLES & _table_names(database_url)
    assert {table: _shape(database_url, table) for table in NEW_COLUMNS} == before
    assert _members(database_url) == [(10, 1, "owner"), (10, 2, "editor")]  # the group's membership is gone
    assert _execute(database_url, "SELECT COUNT(*) FROM workflow_versions") == [(1,)]
    _migrate(database_url, command.downgrade, "0002")  # 0003's own downgrade still finds what it drops
    assert not PROJECT_TABLES & _table_names(database_url)
    upgrade_to_head(database_url)
    assert _schema_diff(database_url) == []


@pytest.mark.parametrize(("url", "expected"), [
    ("sqlite:///data/flowyard.db", "data/flowyard.db.migration-lock"),
    ("sqlite:////srv/flowyard/flowyard.db", "/srv/flowyard/flowyard.db.migration-lock"),
    ("sqlite://", None),
    ("sqlite:///:memory:", None),
    ("postgresql+psycopg://user@host/db", None),
    # SQLite URI filenames (uri=true): the file is the URI's path.
    ("sqlite:///file:/srv/flowyard/flowyard.db?uri=true", "/srv/flowyard/flowyard.db.migration-lock"),
    ("sqlite:///file:///srv/flowyard/flowyard.db?uri=true", "/srv/flowyard/flowyard.db.migration-lock"),
    ("sqlite:///file://localhost/srv/flowyard/flowyard.db?uri=true", "/srv/flowyard/flowyard.db.migration-lock"),
    ("sqlite:///file:data/flowyard.db?mode=rwc&uri=true", "data/flowyard.db.migration-lock"),
    ("sqlite:///file:data/my%2520flowyard.db?uri=true", "data/my flowyard.db.migration-lock"),  # SQLite decodes %20
    ("sqlite:///file::memory:?cache=shared&uri=true", None),
    ("sqlite:///file:shared?mode=memory&cache=shared&uri=true", None),
    ("sqlite:///file:/srv/flowyard.db?vfs=memdb&uri=true", None),
    ("sqlite:///file:?uri=true", None),  # a private temporary database
    # Not URIs: SQLite opens these names as they are.
    ("sqlite:///file:flowyard.db", "file:flowyard.db.migration-lock"),  # no uri=true
    ("sqlite:///shared?mode=memory&cache=shared&uri=true", "shared?cache=shared&mode=memory.migration-lock"),
    ("sqlite:///shared?mode=memory", "shared.migration-lock"),  # pysqlite ignores mode without uri=true
])
def test_migration_lock_file(url, expected):
    path = dbmigrate.migration_lock_path(url)
    assert (str(path) if path else None) == expected


def test_uri_filename_is_locked_next_to_the_database(tmp_path):
    upgrade_to_head(f"sqlite:///file:{tmp_path / 'flowyard.db'}?uri=true")
    assert (tmp_path / "flowyard.db").is_file() and (tmp_path / "flowyard.db.migration-lock").is_file()


def test_shared_memory_database_leaves_no_lock_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    upgrade_to_head("sqlite:///file::memory:?cache=shared&uri=true")
    assert list(tmp_path.iterdir()) == []


SSO_TABLES = {"oidc_providers"}
# The tables 0005 changes, and the columns it adds to them.
SSO_COLUMNS = {"users": {"link_provider_id"}, "group_members": {"source"}}


def _people_in_a_group(database_url):
    """At 0004: users 1-3, the group Support with Ann and Bob, in plain SQL."""
    _add_users(database_url, ["Olivia", "Ann", "Bob"])
    _execute(database_url, "INSERT INTO groups (id, name, name_key, description, may_have_api_keys, created_at, "
                           "updated_at) VALUES (1, 'Support', 'support', '', :no, :now, :now)")
    for user_id in (2, 3):
        _execute(database_url, "INSERT INTO group_members (group_id, user_id) VALUES (1, :user)", {"user": user_id})


def _provider(database_url, provider_id, issuer):
    _execute(database_url, "INSERT INTO oidc_providers (id, name, issuer, client_id, client_secret, scopes, "
                           "groups_claim, allowed_domains, required_groups, mappings, trust_email_without_verified, "
                           "enabled, created_at, updated_at) VALUES (:id, 'Staff', :issuer, 'flowyard', 'v1:x:y', "
                           "'openid email profile', 'groups', '[]', '[]', '[]', :no, :no, :now, :now)",
             {"id": provider_id, "issuer": issuer})


def test_migration_0005_from_empty(database_url):
    _migrate(database_url, command.upgrade, "0005")
    assert SSO_TABLES <= _table_names(database_url)
    users = _shape(database_url, "users")
    assert ("link_provider_id", "INTEGER", True) in users["columns"]
    assert ("fk_users_link_provider_id_oidc_providers", ("link_provider_id",), "oidc_providers", "SET NULL") \
        in users["foreign_keys"]
    assert ("ix_users_link_provider_id", ("link_provider_id",), False) in users["indexes"]
    assert ("uq_users_auth_source_external_id", ("auth_source", "external_id")) in users["unique"]
    assert [column for column in _shape(database_url, "group_members")["columns"] if column[0] == "source"] == \
        [("source", "VARCHAR(40)", False)]
    assert _shape(database_url, "oidc_providers")["unique"] == [("uq_oidc_providers_issuer", ("issuer",))]
    _migrate(database_url, command.upgrade, "head")  # the models are those of the newest step
    assert _schema_diff(database_url) == []


def test_0005_keeps_the_users_and_memberships_of_a_0004_database(database_url):
    _migrate(database_url, command.upgrade, "0004")
    _people_in_a_group(database_url)
    _migrate(database_url, command.upgrade, "0005")
    assert current_revision(database_url) == "0005"
    assert [name for _id, _email, name, _role in _users(database_url)] == ["Olivia", "Ann", "Bob"]
    assert _execute(database_url, "SELECT group_id, user_id, source FROM group_members ORDER BY user_id") == \
        [(1, 2, "manual"), (1, 3, "manual")]
    assert _execute(database_url, "SELECT COUNT(*) FROM users WHERE link_provider_id IS NULL") == [(3,)]
    _migrate(database_url, command.upgrade, "head")  # the models are those of the newest step
    assert _schema_diff(database_url) == []


def test_0005_one_account_per_source_and_external_id(database_url):
    _migrate(database_url, command.upgrade, "0005")
    _add_users(database_url, ["Olivia", "Ann", "Bob"])  # local, external_id NULL: as many as there are
    _execute(database_url, "UPDATE users SET auth_source = 'ldap', external_id = 'uid=ann,dc=example' WHERE id = 2")
    _execute(database_url, "UPDATE users SET auth_source = 'oidc', external_id = 'uid=ann,dc=example' WHERE id = 3")
    with pytest.raises(Exception, match="(?i)unique"):
        _execute(database_url, "UPDATE users SET auth_source = 'ldap' WHERE id = 3")


def test_0005_deleting_a_provider_unlinks_the_accounts_made_for_it(database_url):
    _migrate(database_url, command.upgrade, "0005")
    _add_users(database_url, ["Olivia", "Ann"])
    _provider(database_url, 7, "https://idp.example.com")
    _execute(database_url, "UPDATE users SET auth_source = 'oidc', link_provider_id = 7 WHERE id = 2")
    _execute(database_url, "DELETE FROM oidc_providers WHERE id = 7")
    assert _execute(database_url, "SELECT id, link_provider_id FROM users ORDER BY id") == [(1, None), (2, None)]


def test_0005_downgrade_keeps_the_users_and_memberships_and_restores_0004(database_url):
    _migrate(database_url, command.upgrade, "0004")
    before = {table: _shape(database_url, table) for table in SSO_COLUMNS}
    _people_in_a_group(database_url)
    _migrate(database_url, command.upgrade, "0005")
    # Everything 0005 adds holds something before it goes again.
    _provider(database_url, 7, "https://idp.example.com")
    _execute(database_url, "UPDATE users SET auth_source = 'oidc', link_provider_id = 7 WHERE id = 2")
    _execute(database_url, "UPDATE users SET auth_source = 'ldap', external_id = 'uid=bob,dc=example' WHERE id = 3")
    _execute(database_url, "UPDATE group_members SET source = 'ldap' WHERE user_id = 3")
    _migrate(database_url, command.downgrade, "0004")
    assert current_revision(database_url) == "0004"
    assert not SSO_TABLES & _table_names(database_url)
    assert {table: _shape(database_url, table) for table in SSO_COLUMNS} == before
    assert _execute(database_url, "SELECT id, auth_source, external_id FROM users ORDER BY id") == \
        [(1, "local", None), (2, "oidc", None), (3, "ldap", "uid=bob,dc=example")]
    assert _execute(database_url, "SELECT group_id, user_id FROM group_members ORDER BY user_id") == [(1, 2), (1, 3)]
    upgrade_to_head(database_url)
    assert _schema_diff(database_url) == []


def test_encrypted_values_are_counted_before_0005_creates_the_providers(database_url):
    """The check of the encryption key before migrating counts the encrypted values of tables a
    later migration creates only where they exist already."""
    from flowyard import instance_settings
    from flowyard.db import Database

    _migrate(database_url, command.upgrade, "0004")
    database = Database(database_url)
    try:
        assert instance_settings.encryption_key_status(database) == (None, 0)
    finally:
        database.dispose()


# What 0006 stores for the six named colours of before: their squares in the dark theme.
NAMED_COLORS = {"grey": "#a39fad", "yellow": "#f0c25e", "blue": "#7db2ff", "violet": "#c2a2ff", "green": "#5fd0ae",
                "red": "#f07a7a"}


def _projects_coloured(database_url, colors):
    """Olivia's personal project in the first colour, then a team project for each other one."""
    _add_users(database_url, ["Olivia"])
    for number, color in enumerate(colors, start=1):
        kind, name = ("personal", "") if number == 1 else ("team", f"Team {number}")
        _execute(database_url, "INSERT INTO projects (id, kind, owner_user_id, name, name_key, color, description, "
                               "created_at, updated_at) VALUES (:id, :kind, 1, :name, :key, :color, '', :now, :now)",
                 {"id": number, "kind": kind, "name": name, "key": name.lower(), "color": color})


def _colors(database_url):
    return [color for (color,) in _execute(database_url, "SELECT color FROM projects ORDER BY id")]


def test_0006_stores_the_named_colours_as_their_codes(database_url):
    _migrate(database_url, command.upgrade, "0005")
    # What no page could store (an unknown name, a code in capitals) is made one too.
    _projects_coloured(database_url, [*NAMED_COLORS, "pink", "#ABCDEF", "#7db2ff"])
    _migrate(database_url, command.upgrade, "0006")
    assert current_revision(database_url) == "0006"
    assert _colors(database_url) == [*NAMED_COLORS.values(), "#a39fad", "#abcdef", "#7db2ff"]
    _migrate(database_url, command.upgrade, "head")  # the models are those of the newest step
    assert _schema_diff(database_url) == []


def test_0006_downgrade_gives_every_code_its_nearest_name(database_url):
    _migrate(database_url, command.upgrade, "0005")
    codes = [*NAMED_COLORS.values(), "#1a237e", "#ff8000", "#ff69b4", "#00ff00", "#8000ff", "#808080", "#101010",
             "#fafafa"]
    _projects_coloured(database_url, codes)
    _migrate(database_url, command.upgrade, "0006")
    _migrate(database_url, command.downgrade, "0005")
    assert current_revision(database_url) == "0005"
    assert _colors(database_url) == [*NAMED_COLORS, "blue", "yellow", "red", "green", "violet", "grey", "grey",
                                     "grey"]
    _migrate(database_url, command.upgrade, "0006")  # and back: the named ones are their codes again
    assert _colors(database_url)[:6] == list(NAMED_COLORS.values())


def test_0007_adds_the_key_selection_and_goes_back(database_url):
    _migrate(database_url, command.upgrade, "0007")
    assert current_revision(database_url) == "0007"
    engine = sqlalchemy.create_engine(database_url)
    try:
        tables = sqlalchemy.inspect(engine).get_table_names()
        assert {"api_key_projects", "api_key_workflows"} <= set(tables)
        assert "limited" in {column["name"] for column in sqlalchemy.inspect(engine).get_columns("api_keys")}
    finally:
        engine.dispose()
    _migrate(database_url, command.downgrade, "0006")
    engine = sqlalchemy.create_engine(database_url)
    try:
        assert "api_key_projects" not in sqlalchemy.inspect(engine).get_table_names()
        assert "limited" not in {column["name"] for column in sqlalchemy.inspect(engine).get_columns("api_keys")}
    finally:
        engine.dispose()
    _migrate(database_url, command.upgrade, "head")
    assert _schema_diff(database_url) == []


def test_0008_adds_the_trash_and_going_back_drops_what_is_in_it(database_url):
    _migrate(database_url, command.upgrade, "0008")
    assert current_revision(database_url) == "0008"
    engine = sqlalchemy.create_engine(database_url)
    try:
        for table in ("projects", "workflows"):
            assert {"deleted_at", "deleted_by"} <= {c["name"] for c in sqlalchemy.inspect(engine).get_columns(table)}
    finally:
        engine.dispose()
    _migrate(database_url, command.downgrade, "0007")
    engine = sqlalchemy.create_engine(database_url)
    try:
        assert "deleted_at" not in {c["name"] for c in sqlalchemy.inspect(engine).get_columns("workflows")}
    finally:
        engine.dispose()
    _migrate(database_url, command.upgrade, "head")
    assert _schema_diff(database_url) == []


def test_0008_goes_back_with_things_in_the_trash(database_url):
    """Review I3: the trash holds a workflow with versions, tags and a key's choice, and a project
    with members; going back deletes them with what refers to them (on SQLite the foreign keys
    are off while migrating, and the check after the step finds no orphan)."""
    from flowyard import accounts, api_keys, projects, workflows
    from flowyard.db import Database

    _migrate(database_url, command.upgrade, "head")
    database = Database(database_url)
    try:
        with database.session() as db:
            owner = accounts.create_first_admin(db, email="o@example.com", name="Olivia", password="pass-word-1")
            team = projects.create_team(db, owner, name="Gone", color="#7db2ff", description="")
            kept = workflows.create(db, owner, name="Kept", project_id=team.id)
            binned = workflows.create(db, owner, name="Binned", project_id=team.id)
            workflows.update(db, owner, binned.id, name="Binned", description="", tags=["only-binned"])
            api_keys.create_service(db, owner, name="K", scopes=["*"], workflow_ids=[binned.id])
            workflows.delete(db, owner, binned.id)
            workflows.delete(db, owner, kept.id)
            projects.delete(db, owner, team.id)
            db.commit()
    finally:
        database.dispose()
    _migrate(database_url, command.downgrade, "0007")
    assert current_revision(database_url) == "0007"
    assert [row for row in _execute(database_url, "SELECT id FROM workflows")] == []
    assert [row for row in _execute(database_url, "SELECT id FROM projects WHERE kind = 'team'")] == []
    _migrate(database_url, command.upgrade, "head")


def test_0009_makes_owners_admins(database_url):
    """Design of roles and workflow permissions, W1: an owner of the instance is an admin after
    0009; going back makes the oldest active local admin with a password the owner."""
    _migrate(database_url, command.upgrade, "0008")
    types = (bindparam("now", type_=DateTime(timezone=True)), bindparam("no", type_=Boolean()))
    engine = make_engine(database_url)
    with engine.begin() as conn:
        for number, (role, source, password) in enumerate((("member", "local", "x"), ("owner", "local", "x"),
                                                           ("admin", "ldap", None), ("admin", "local", "x")), start=1):
            conn.execute(text("INSERT INTO users (id, email, name, instance_role, disabled, auth_source, password_hash, "
                              "created_at) VALUES (:id, :email, 'U', :role, :no, :source, :password, :now)")
                         .bindparams(*types), {"id": number, "email": f"u{number}@example.com", "role": role,
                                               "source": source, "password": password, "now": datetime.now(UTC),
                                               "no": False})
    engine.dispose()
    _migrate(database_url, command.upgrade, "0009")
    roles = [role for (role,) in _execute(database_url, "SELECT instance_role FROM users ORDER BY id")]
    assert roles == ["member", "admin", "admin", "admin"]
    _migrate(database_url, command.downgrade, "0008")
    roles = [role for (role,) in _execute(database_url, "SELECT instance_role FROM users ORDER BY id")]
    assert roles == ["member", "owner", "admin", "admin"]


def test_0010_adds_the_members_of_workflows_and_going_back_drops_them(database_url):
    """Design of roles and workflow permissions, W3."""
    _migrate(database_url, command.upgrade, "0010")
    engine = sqlalchemy.create_engine(database_url)
    try:
        columns = {c["name"] for c in sqlalchemy.inspect(engine).get_columns("workflow_members")}
        assert columns == {"id", "workflow_id", "user_id", "group_id", "role", "added_by", "added_at"}
    finally:
        engine.dispose()
    _migrate(database_url, command.downgrade, "0009")
    engine = sqlalchemy.create_engine(database_url)
    try:
        assert "workflow_members" not in sqlalchemy.inspect(engine).get_table_names()
    finally:
        engine.dispose()


def test_0015_moves_the_workflow_on_error_into_the_start_steps_and_back(database_url, monkeypatch):
    """Plan 17, Task 7 (spec 2026-11-28-flowyard-action-on-failure-design.md): the Workflow on error goes
    into each start step without an action of the newest, the UAT and the production version, and of the
    runs that wait or run (review of plan 17, minor 6); going back fills the columns from the production
    version's first start step that runs a workflow."""
    from flowyard import accounts, projects, workflow_versions, workflows
    from flowyard.db import Database
    from flowyard.models import WorkflowVersion
    from tests._engine import definition, edge, fields, node

    on_error = definition([node("e", "errorTrigger", "On error"), node("s", "set", "Say", fields(("x", "1")), 200)],
                          [edge("e", "s")])
    hook = node("w", "webhookTrigger", "Hook", {"path": "m15"}, 0, 300, settings={"on_failure": {"run": "step", "node": "o"}})
    production = definition([node("m", "manualTrigger", "Start"), node("d", "set", "Do", fields(("x", "1")), 200),
                             hook, node("o", "errorTrigger", "Oops", None, 0, 200)], [edge("m", "d"), edge("w", "d")])
    uat = definition([node("m", "manualTrigger", "Start"), node("d", "set", "Do", fields(("x", "2")), 200)],
                     [edge("m", "d")])
    _migrate(database_url, command.upgrade, "0014")
    # today's save makes the versions of 0014 here; the tokens of Webhook steps (0027) are no table yet
    from flowyard.runs import webhook_tokens
    monkeypatch.setattr(webhook_tokens, "tidy", lambda *args, **kwargs: None)
    # nor do the paths know their kind (0033): 0015 is about the actions on failure, not the paths
    monkeypatch.setattr(workflow_versions, "_hold_paths", lambda *args, **kwargs: None)
    from flowyard.runs import form_logins  # nor the forms' logins (0033)
    monkeypatch.setattr(form_logins, "tidy", lambda *args, **kwargs: None)
    from flowyard.runs import pins  # nor the editor's pins (0045)
    monkeypatch.setattr(pins, "drop_all", lambda *args, **kwargs: None)
    monkeypatch.setattr(workflow_versions.workflow_drafts, "end", lambda *args, **kwargs: None)  # nor the drafts (0048)
    database = Database(database_url)
    try:
        with database.session() as db:
            db.execute(text("ALTER TABLE users ADD COLUMN directory_number VARCHAR(64)"))  # nor today's accounts (0056)
            for name in ("uat", "production"):  # nor what a person turned off (0058)
                db.execute(text(f"ALTER TABLE workflows ADD COLUMN {name}_stopped BOOLEAN DEFAULT false NOT NULL"))
            db.execute(text("ALTER TABLE workflows ADD COLUMN files_kept_hours INTEGER"))  # nor its files' time (0059)
            db.commit()
            owner = accounts.create_first_admin(db, email="o@example.com", name="Olivia", password="pass-word-1")
            team = projects.create_team(db, owner, name="Team", color="#7db2ff", description="")
            handler = workflows.create(db, owner, name="Handler", project_id=team.id).id
            flow = workflows.create(db, owner, name="Flow", project_id=team.id).id
            workflow_versions.save(db, owner, handler, target="production", base_version=1, definition=on_error)
            workflow_versions.save(db, owner, flow, target="production", base_version=1, definition=production)
            workflow_versions.save(db, owner, flow, target="uat", base_version=2, definition=uat)
            owner_id = owner.id
            db.flush()
            db.execute(text("ALTER TABLE users DROP COLUMN directory_number"))
            db.execute(text("ALTER TABLE workflows DROP COLUMN files_kept_hours"))
            for name in ("uat", "production"):
                db.execute(text(f"ALTER TABLE workflows DROP COLUMN {name}_stopped"))
            db.commit()
    finally:
        database.dispose()
    # The runs as 0014 stores them (the model has the columns of later revisions).
    import json as json_text

    as_json = "CAST({} AS JSON)" if database_url.startswith("postgresql") else "{}"
    runs = {}
    for status in ("queued", "running", "success"):
        _execute(database_url, "INSERT INTO executions (workflow_id, environment, trigger_type, start_node_id, "
                               "version_number, definition, start_items, status, queued_at, cancel_requested) "
                               f"VALUES (:flow, 'production', 'manualTrigger', 'm', 2, {as_json.format(':definition')}, "
                               f"{as_json.format(':items')}, :status, :now, :no)",
                 {"flow": flow, "definition": json_text.dumps(production), "items": "[]", "status": status})
        runs[status] = _execute(database_url, "SELECT MAX(id) FROM executions")[0][0]
    _execute(database_url, "UPDATE workflows SET error_workflow_id = :handler, error_workflow_set_by = :owner "
                           "WHERE id = :flow", {"handler": handler, "owner": owner_id, "flow": flow})
    _migrate(database_url, command.upgrade, "0015")
    chosen = {"run": "workflow", "workflow": handler, "set_by": owner_id}

    def actions():
        database = Database(database_url)
        try:
            with database.session() as db:
                return {version.number: {n["id"]: (n.get("settings") or {}).get("on_failure") for n in version.definition["nodes"]}
                        for version in db.query(WorkflowVersion).filter_by(workflow_id=flow)}
        finally:
            database.dispose()

    assert actions() == {1: {}, 2: {"m": chosen, "d": None, "w": {"run": "step", "node": "o"}, "o": None},
                         3: {"m": chosen, "d": None}}
    import json as json_text  # read as stored: the model has the columns of later revisions

    def start_of(run_id):
        stored = _execute(database_url, "SELECT definition FROM executions WHERE id = :id", {"id": run_id})[0][0]
        loaded = json_text.loads(stored) if isinstance(stored, str) else stored
        return (next(n for n in loaded["nodes"] if n["id"] == "m").get("settings") or {}).get("on_failure")

    started = {status: start_of(run_id) for status, run_id in runs.items()}
    assert started == {"queued": chosen, "running": chosen, "success": None}
    engine = sqlalchemy.create_engine(database_url)
    try:
        assert not {"error_workflow_id", "error_workflow_set_by"} & \
            {column["name"] for column in sqlalchemy.inspect(engine).get_columns("workflows")}
    finally:
        engine.dispose()
    _migrate(database_url, command.downgrade, "0014")
    assert _execute(database_url, "SELECT error_workflow_id, error_workflow_set_by FROM workflows WHERE id = :flow",
                    {"flow": flow}) == [(handler, owner_id)]
    _migrate(database_url, command.upgrade, "head")


def test_0016_adds_the_listeners_of_test_calls_and_going_back_drops_them(database_url):
    """Plan 18, Task 1: webhook_tests, both ways, on both databases."""
    def tables():
        engine = sqlalchemy.create_engine(database_url)
        try:
            return "webhook_tests" in sqlalchemy.inspect(engine).get_table_names()
        finally:
            engine.dispose()

    _migrate(database_url, command.upgrade, "0016")
    assert tables()
    _migrate(database_url, command.downgrade, "0015")
    assert not tables()
    _migrate(database_url, command.upgrade, "head")


def test_0017_adds_the_answer_of_a_run_and_going_back_drops_it(database_url):
    """Plan 18, Task 6: executions.response, both ways, on both databases."""
    def has_it():
        engine = sqlalchemy.create_engine(database_url)
        try:
            return "response" in {column["name"] for column in sqlalchemy.inspect(engine).get_columns("executions")}
        finally:
            engine.dispose()

    _migrate(database_url, command.upgrade, "0017")
    assert has_it()
    _migrate(database_url, command.downgrade, "0016")
    assert not has_it()
    _migrate(database_url, command.upgrade, "head")


def test_0018_adds_what_a_run_to_a_step_needs_and_going_back_drops_it(database_url):
    """Plan 19, Task 3: executions.stop_at and reused, execution_steps.reused, webhook_tests.stop_at."""
    def columns():
        engine = sqlalchemy.create_engine(database_url)
        try:
            found = sqlalchemy.inspect(engine)
            return ({column["name"] for column in found.get_columns("executions")} & {"stop_at", "reused"},
                    {column["name"] for column in found.get_columns("execution_steps")} & {"reused"},
                    {column["name"] for column in found.get_columns("webhook_tests")} & {"stop_at"})
        finally:
            engine.dispose()

    _migrate(database_url, command.upgrade, "0018")
    assert columns() == ({"stop_at", "reused"}, {"reused"}, {"stop_at"})
    _migrate(database_url, command.downgrade, "0017")
    assert columns() == (set(), set(), set())
    _migrate(database_url, command.upgrade, "head")


def test_0019_adds_the_parent_of_a_called_run_and_the_times_of_a_step(database_url):
    """Plan 20, Task 1: executions.parent_execution_id (a run of Run a workflow), execution_steps.times
    (how many batches of a loop a step ran)."""
    def columns():
        engine = sqlalchemy.create_engine(database_url)
        try:
            found = sqlalchemy.inspect(engine)
            return ({column["name"] for column in found.get_columns("executions")} & {"parent_execution_id", "call_depth"},
                    {column["name"] for column in found.get_columns("execution_steps")} & {"times"})
        finally:
            engine.dispose()

    _migrate(database_url, command.upgrade, "0019")
    assert columns() == ({"parent_execution_id", "call_depth"}, {"times"})
    if database_url.startswith("sqlite"):  # the table is made again for its foreign key: an id stays never given again
        engine = sqlalchemy.create_engine(database_url)
        try:
            with engine.connect() as conn:
                made = conn.execute(sqlalchemy.text("SELECT sql FROM sqlite_master WHERE name = 'executions'")).scalar()
        finally:
            engine.dispose()
        assert "AUTOINCREMENT" in made
    _migrate(database_url, command.downgrade, "0018")
    assert columns() == (set(), set())
    _migrate(database_url, command.upgrade, "head")


def test_0020_adds_credentials_and_their_grants(database_url):
    """Plan 21, Task 1: credentials (values encrypted, hosts, the UAT exception) and credential_members."""
    def tables():
        engine = sqlalchemy.create_engine(database_url)
        try:
            return {"credentials", "credential_members"} & set(sqlalchemy.inspect(engine).get_table_names())
        finally:
            engine.dispose()

    _migrate(database_url, command.upgrade, "0020")
    assert tables() == {"credentials", "credential_members"}
    _migrate(database_url, command.downgrade, "0019")
    assert tables() == set()
    _migrate(database_url, command.upgrade, "head")


def test_0021_keeps_the_version_a_listener_runs(database_url):
    """Plan 21, Task 3: webhook_tests.version_number (one who may not edit listens with the UAT version)."""
    def columns():
        engine = sqlalchemy.create_engine(database_url)
        try:
            return {column["name"] for column in sqlalchemy.inspect(engine).get_columns("webhook_tests")} & {"version_number"}
        finally:
            engine.dispose()

    _migrate(database_url, command.upgrade, "0021")
    assert columns() == {"version_number"}
    _migrate(database_url, command.downgrade, "0020")
    assert columns() == set()
    _migrate(database_url, command.upgrade, "head")


def test_tables_that_never_give_an_id_again_keep_it_at_head(database_url):
    """Review of plan 24, C2: a batch that makes a table again on SQLite must say sqlite_autoincrement, or an id
    of something deleted comes back (a version naming a deleted credential would reach a new one)."""
    if not database_url.startswith("sqlite"):
        return
    from flowyard.models import Base

    _migrate(database_url, command.upgrade, "head")
    engine = sqlalchemy.create_engine(database_url)
    try:
        with engine.connect() as conn:
            for table in Base.metadata.sorted_tables:
                if table.dialect_kwargs.get("sqlite_autoincrement"):
                    made = conn.execute(sqlalchemy.text("SELECT sql FROM sqlite_master WHERE name = :name"),
                                        {"name": table.name}).scalar()
                    assert "AUTOINCREMENT" in made, table.name
    finally:
        engine.dispose()


def test_0026_adds_the_debug_columns_and_keeps_autoincrement(database_url):
    """Plan 26: columns added, the executions not made again (their AUTOINCREMENT on SQLite stays)."""
    _migrate(database_url, command.upgrade, "0026")
    engine = sqlalchemy.create_engine(database_url)
    try:
        found = sqlalchemy.inspect(engine)
        assert {"debug", "stop_before"} <= {column["name"] for column in found.get_columns("executions")}
        assert "stop_before" in {column["name"] for column in found.get_columns("webhook_tests")}
        if database_url.startswith("sqlite"):
            with engine.connect() as conn:
                made = conn.execute(sqlalchemy.text("SELECT sql FROM sqlite_master WHERE name = 'executions'")).scalar()
            assert "AUTOINCREMENT" in made
    finally:
        engine.dispose()
    _migrate(database_url, command.downgrade, "0025")
    engine = sqlalchemy.create_engine(database_url)
    try:
        assert "debug" not in {column["name"] for column in sqlalchemy.inspect(engine).get_columns("executions")}
        if database_url.startswith("sqlite"):  # going back makes the table again: AUTOINCREMENT kept (review M7)
            with engine.connect() as conn:
                made = conn.execute(sqlalchemy.text("SELECT sql FROM sqlite_master WHERE name = 'executions'")).scalar()
            assert "AUTOINCREMENT" in made
    finally:
        engine.dispose()
    _migrate(database_url, command.upgrade, "head")
    assert _schema_diff(database_url) == []


def _run(database_url, *statements):
    """The statements in one transaction; the first value the last of them gives."""
    engine = sqlalchemy.create_engine(database_url)
    try:
        with engine.begin() as conn:
            return [conn.execute(text(one)) for one in statements][-1].scalar()
    finally:
        engine.dispose()


def test_0056_gives_no_number_twice_and_goes_back(database_url):
    """The audit of 24. 12.: on SQLite the next account, group or workflow got the number of a deleted one, and a draft or
    a waiting run that named the old one called the new one."""
    now, run = "2026-12-24 00:00:00", functools.partial(_run, database_url)
    add = ("INSERT INTO users (email, name, instance_role, disabled, auth_source, created_at) VALUES "
           f"('%s@example.com', 'A', 'member', {'0' if database_url.startswith('sqlite') else 'false'}, 'local', '{now}')")
    _migrate(database_url, command.upgrade, "0055")
    first = run(add % "a", "SELECT max(id) FROM users")
    if database_url.startswith("sqlite"):  # number 7 went before the update: the audit log knows it
        first = 7
        run(f"INSERT INTO audit_events (at, action, target_type, target_id, details) VALUES ('{now}', 'user.deleted', "
            "'user', '7', '{}')", "SELECT 1")
    _migrate(database_url, command.upgrade, "0056")
    assert run("SELECT name FROM users") == "A"
    assert run("DELETE FROM users", add % "b", "SELECT id FROM users") == first + 1
    _migrate(database_url, command.downgrade, "0055")
    assert run("SELECT count(created_at) FROM run_files") == 0
    _migrate(database_url, command.upgrade, "head")


@pytest.mark.parametrize("development", [False, True])
def test_0057_gives_no_number_of_a_log_twice_and_goes_back(database_url, development):
    """Plans 85 and 86: what of a log was sent on is known by its number; with every older request gone the next one began
    at 1 again. The sessions there are go on, with what 1.2.2 knew of them; a `development` version of 0056 took that away."""
    now, no = "2026-12-24 00:00:00", "0" if database_url.startswith("sqlite") else "false"
    run = functools.partial(_run, database_url)
    asked = ("INSERT INTO api_requests (at, key_name, method, path, status, duration_ms) VALUES "
             f"('{now}', 'k', 'GET', '/api/v1/me', 200, 1)")
    happened = f"INSERT INTO audit_events (at, action, details) VALUES ('{now}', 'user.login', '{{}}')"
    _migrate(database_url, command.upgrade, "0056")
    run("INSERT INTO users (email, name, instance_role, disabled, auth_source, created_at) "
        f"VALUES ('a@example.com', 'A', 'member', {no}, 'local', '{now}')", asked, asked, happened, "SELECT 1")
    seen = ("created_at", "last_seen_at", "ip", "user_agent")
    if development:
        run(*(f"ALTER TABLE user_sessions DROP COLUMN {name}" for name in seen), "SELECT 1")
        run(f"INSERT INTO user_sessions (id, token_hash, user_id, expires_at) SELECT 's', 't', id, '{now}' FROM users", "SELECT 1")
    else:
        run(f"INSERT INTO user_sessions (id, token_hash, user_id, expires_at, {', '.join(seen)}) SELECT 's', 't', id, '{now}', "
            f"'{now}', '{now}', '192.0.2.1', '{'x' * 400}' FROM users", "SELECT 1")
    _migrate(database_url, command.upgrade, "0057")
    assert run("DELETE FROM api_requests", asked, "SELECT id FROM api_requests") == 3
    assert run("DELETE FROM audit_events", happened, "SELECT id FROM audit_events") == 2
    kept = "created_at IS NULL AND agent IS NULL" if development else f"seen_at = created_at AND ip = '192.0.2.1' AND agent = '{'x' * 300}'"
    assert run(f"SELECT count(*) FROM user_sessions WHERE {kept}") == 1
    _migrate(database_url, command.downgrade, "0056")
    assert run("SELECT count(last_seen_at) FROM user_sessions") == 1 and run("SELECT count(*) FROM api_requests") == 1
    _migrate(database_url, command.upgrade, "head")
    assert _schema_diff(database_url) == []


def _by_time(**chosen):
    """The schedule of a task, as Settings kept it."""
    return json.dumps({"on": True, "at": "02:00", "every": "week", "keep": 7, "folder": "", "files": False, "days": 2, "weekday": 0,
                       "hours": 1, **chosen})


@pytest.mark.parametrize(("before", "after", "back"), [
    ({}, {}, {"api.log_retention_days": "30"}),
    ({"log.max_mb": "20", "log.backups": "7"}, {"log.rotation": {"unit": "mb", "at": 20, "backups": 7}},
     {"log.max_mb": "20", "log.backups": "7", "api.log_retention_days": "30"}),
    ({"log.backups": "0"}, {"log.rotation": {"backups": 0}}, {"log.backups": "0", "api.log_retention_days": "30"}),
    ({"log.max_mb": "odd", "log.backups": ""}, {}, {"api.log_retention_days": "30"}),
    # the application log's new file at a time of day: after so many days
    ({"tasks.log_rotation.schedule": _by_time(), "log.max_mb": "20", "log.backups": "3"},
     {"log.rotation": {"unit": "days", "at": 7, "backups": 3}}, {"log.backups": "3", "api.log_retention_days": "30"}),
    ({"tasks.log_rotation.schedule": _by_time(every="days", days=5)}, {"log.rotation": {"unit": "days", "at": 5}}, {"api.log_retention_days": "30"}),
    ({"tasks.log_rotation.schedule": _by_time(every="day")}, {"log.rotation": {"unit": "days", "at": 1}}, {"api.log_retention_days": "30"}),
    ({"tasks.log_rotation.schedule": _by_time(every="hours")}, {"log.rotation": {"unit": "days", "at": 1}}, {"api.log_retention_days": "30"}),
    ({"tasks.log_rotation.schedule": _by_time(on=False), "log.max_mb": "20", "tasks.api_log.schedule": "no JSON"},
     {"log.rotation": {"unit": "mb", "at": 20}}, {"log.max_mb": "20", "api.log_retention_days": "30"}),
    # a request with an API key stays about as long as it did: half of the days in the log, half in an older one
    ({"api.log_retention_days": "90"}, {"log.rotation.api": {"at": 45, "unit": "days", "backups": 1}}, {"api.log_retention_days": "90"}),
    ({"api.log_retention_days": "7"}, {"log.rotation.api": {"at": 3, "unit": "days", "backups": 1}}, {"api.log_retention_days": "6"}),
    ({"api.log_retention_days": "1"}, {"log.rotation.api": {"at": 1, "unit": "days", "backups": 0}}, {"api.log_retention_days": "1"}),
    ({"api.log_retention_days": "0"}, {"log.rotation.api": {"at": 1, "unit": "days", "backups": 0}}, {"api.log_retention_days": "1"}),
    # a log is put aside after a year at most: more of them
    ({"api.log_retention_days": "730"}, {"log.rotation.api": {"at": 365, "unit": "days", "backups": 1}}, {"api.log_retention_days": "730"}),
    ({"api.log_retention_days": "1000"}, {"log.rotation.api": {"at": 365, "unit": "days", "backups": 2}}, {"api.log_retention_days": "1095"}),
    ({"api.log_retention_days": "3650"}, {"log.rotation.api": {"at": 365, "unit": "days", "backups": 9}}, {"api.log_retention_days": "3650"}),
    ({"api.log_retention_days": "30", "tasks.api_log.schedule": _by_time(every="hours")},
     {"log.rotation.api": {"at": 15, "unit": "days", "backups": 1}}, {"api.log_retention_days": "30"}),
    ({"api.log_retention_days": "30", "tasks.api_log.schedule": _by_time(on=False)}, {"log.rotation.api": {"at": None}},
     {"api.log_retention_days": "3650"}),
])
def test_0058_takes_over_how_the_logs_were_kept(database_url, before, after, back):
    """Plan 88: of two tasks one is left, and it is another one than it was: neither its schedule nor its last run stays."""
    now, engine = datetime(2026, 12, 26, tzinfo=UTC), sqlalchemy.create_engine(database_url)
    names = ("backup", "api_log", "log_rotation")
    _migrate(database_url, command.upgrade, "0057")
    stored = "SELECT key, value FROM settings WHERE key != 'default_language' ORDER BY key"
    try:
        with engine.begin() as conn:
            for key, value in {**before, "tasks.trash.schedule": "kept"}.items():
                conn.execute(text("INSERT INTO settings (key, value, is_secret, updated_at) VALUES (:key, :value, :no, :now)"),
                             {"key": key, "value": value, "no": False, "now": now})
            for name in names:
                conn.execute(text("INSERT INTO maintenance_tasks (name, created_at, outcome) VALUES (:name, :now, 'ok')"), {"name": name, "now": now})
                conn.execute(text("INSERT INTO notification_states (key, failing, changed_at) VALUES (:key, :no, :now)"),
                             {"key": f"task:{name}", "no": False, "now": now})
        _migrate(database_url, command.upgrade, "0058")
        with engine.connect() as conn:
            found = dict(conn.execute(text(stored)).all())
            assert found.pop("tasks.trash.schedule") == "kept" and {key: json.loads(value) for key, value in found.items()} == after
            assert conn.execute(text("SELECT name FROM maintenance_tasks")).scalars().all() == ["backup"]
            assert conn.execute(text("SELECT key FROM notification_states")).scalars().all() == ["task:backup"]
        _migrate(database_url, command.downgrade, "0057")
        with engine.connect() as conn:
            assert dict(conn.execute(text(stored)).all()) == {**back, "tasks.trash.schedule": "kept"}
        _migrate(database_url, command.upgrade, "head")
    finally:
        engine.dispose()


def test_0058_leaves_an_older_flowyard_only_what_it_knows(database_url):
    """Its task Rotate the log would start a new file as often as the task of today looks: every hour."""
    chosen = {"log.rotation": {"at": 30, "unit": "days", "backups": 80}, "log.rotation.api": {"at": 10, "unit": "mb", "backups": 5},
              "log.rotation.audit": {"at": 5, "unit": "days", "backups": 5}, "tasks.log_rotation.schedule": json.loads(_by_time(every="hours"))}
    kept = [*chosen, *(f"log.rotation.{log}.{what}" for log in ("api", "audit") for what in ("pending", "last"))]
    _migrate(database_url, command.upgrade, "0058")
    engine = sqlalchemy.create_engine(database_url)
    try:
        with engine.begin() as conn:
            for key in kept:
                conn.execute(text("INSERT INTO settings (key, value, is_secret, updated_at) VALUES (:key, :value, :no, :now)"),
                             {"key": key, "value": json.dumps(chosen.get(key)), "no": False, "now": datetime(2026, 12, 26, tzinfo=UTC)})
        _migrate(database_url, command.downgrade, "0057")
        with engine.connect() as conn:
            left = dict(conn.execute(text("SELECT key, value FROM settings WHERE key != 'default_language'")).all())
        assert left == {"log.backups": "50", "api.log_retention_days": "3650"}
    finally:
        engine.dispose()


def test_0058_knows_what_a_person_turned_off(database_url):
    """What a person's last switch turned off, a save leaves off: it asked the audit log, which rotates now."""
    from flowyard import audit
    from flowyard.db import Database
    from tests._world import build

    _migrate(database_url, command.upgrade, "head")
    database = Database(database_url)
    _people, ids = build(database)
    with database.session() as db:
        for name, switched in (("Invoices", {"uat": True}), ("Invoices", {"uat": False}), ("Invoices", {"production": True}),
                               ("Plan", {"production": False}), ("Plan", {"production": True}), ("Notes", {"uat": False, "production": False}),
                               ("a deleted one", {"uat": False}), ("List", {"name": "nothing of it"})):
            audit.record(db, "workflow.environment_switched", target_type="workflow", target_id=ids.get(name, 999_999), details=switched)
        audit.record(db, "workflow.renamed", target_type="workflow", target_id=ids["List"], details={"uat": False})
    database.dispose()
    _migrate(database_url, command.downgrade, "0057")
    _migrate(database_url, command.upgrade, "0058")
    engine = sqlalchemy.create_engine(database_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT name, uat_stopped, production_stopped FROM workflows")).all()
        assert {name: (bool(uat), bool(production)) for name, uat, production in rows} == \
            {"Invoices": (True, False), "Plan": (False, False), "Notes": (True, True), "List": (False, False)}
    finally:
        engine.dispose()
    _migrate(database_url, command.upgrade, "head")
    assert _schema_diff(database_url) == []


def test_0059_gives_the_files_there_the_time_of_their_run(database_url):
    """Plan 90: a file had no time of its own; the list of the oldest would have had them all of today."""
    now, no = "2026-12-24 00:00:00", "0" if database_url.startswith("sqlite") else "false"
    _migrate(database_url, command.upgrade, "0058")
    engine = sqlalchemy.create_engine(database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text(f"INSERT INTO projects (name, name_key, kind, description, color, created_at, updated_at) VALUES ('T', 't', 'team', '', '#7db2ff', '{now}', '{now}')"))
            conn.execute(text("INSERT INTO workflows (project_id, name, name_key, description, uat_active, production_active, created_at, updated_at) "
                              f"VALUES (1, 'F', 'f', '', {no}, {no}, '{now}', '{now}')"))
            for day in (20, 22):
                conn.execute(text("INSERT INTO executions (workflow_id, environment, trigger_type, start_node_id, definition, start_items, status, queued_at, "
                                  f"cancel_requested) VALUES (1, 'uat', 'manualTrigger', 'a', '{{}}', '[]', 'success', '2026-12-{day} 10:00:00', {no})"))
            for name, run in (("one", 1), ("two", 2), ("three", 2)):
                conn.execute(text("INSERT INTO run_files (id, execution_id, name, mime, size, sha256) VALUES (:id, :run, 'a.txt', 'text/plain', 3, 'x')"), {"id": name, "run": run})
        for _again in range(2):
            _migrate(database_url, command.upgrade, "head")
            assert _schema_diff(database_url) == []
            with engine.connect() as conn:
                rows = conn.execute(text("SELECT id, created_at, last_used_at, deleted_at FROM run_files ORDER BY id")).all()
                assert [(row.id, str(row.created_at)[:19], row.last_used_at, row.deleted_at) for row in rows] == [
                    ("one", "2026-12-20 10:00:00", None, None), ("three", "2026-12-22 10:00:00", None, None), ("two", "2026-12-22 10:00:00", None, None)]
                assert conn.execute(text("SELECT files_kept_hours FROM workflows")).scalar() is None
            _migrate(database_url, command.downgrade, "0058")
    finally:
        engine.dispose()


def test_0056_keeps_what_keys_read_and_writes_the_directory_s_names_in_one_form(database_url):
    """The audit of 24. 12.: the runs are an area of their own; "\\2c" and "\\," were two names for one entry."""
    now, no = "2026-12-24 00:00:00", "0" if database_url.startswith("sqlite") else "false"
    engine = sqlalchemy.create_engine(database_url)
    _migrate(database_url, command.upgrade, "0055")
    with engine.begin() as conn:
        for number, name in enumerate(("cn=smith\\2c john,dc=x", "cn=smith\\, jane,dc=x", "uid=b+cn=a,dc=x"), 1):
            conn.execute(text("INSERT INTO users (email, name, instance_role, disabled, auth_source, external_id, created_at) "
                              f"VALUES ('{number}@example.com', 'A', 'member', {no}, 'ldap', :name, '{now}')"), {"name": name})
        for key, value in (("ldap.mappings", '[{"group": "cn=sales\\\\2c emea,dc=x", "role": "admin"}]'),
                           ("ldap.required_group", "cn=a\\2cb,dc=x")):
            conn.execute(text(f"INSERT INTO settings (key, value, is_secret, updated_at) VALUES (:key, :value, {no}, '{now}')"), {"key": key, "value": value})
        for name, scopes in (("flows", '["workflows:read", "users:read"]'), ("all", '["*"]'), ("people", '["users:read"]')):
            conn.execute(text("INSERT INTO api_keys (kind, name, token_hash, preview, scopes, limited, created_at) VALUES "
                              f"('service', :name, :name, 'x', :scopes, {no}, '{now}')"), {"name": name, "scopes": scopes})

    def read(query):
        with engine.connect() as conn:
            return conn.execute(text(query)).scalars().all()

    def scopes():
        return [json.loads(one) if isinstance(one, str) else one for one in read("SELECT scopes FROM api_keys ORDER BY id")]

    _migrate(database_url, command.upgrade, "0056")
    assert read("SELECT external_id FROM users ORDER BY id") == [
        "cn=smith\\, john,dc=x", "cn=smith\\, jane,dc=x", "cn=a+uid=b,dc=x"]
    assert read("SELECT value FROM settings WHERE key = 'ldap.required_group'") == ["cn=a\\,b,dc=x"]
    assert json.loads(read("SELECT value FROM settings WHERE key = 'ldap.mappings'")[0]) == [
        {"group": "cn=sales\\, emea,dc=x", "role": "admin"}]
    assert scopes() == [["workflows:read", "executions:read", "users:read"], ["*"], ["users:read"]]
    _migrate(database_url, command.downgrade, "0055")
    assert scopes() == [["workflows:read", "users:read"], ["*"], ["users:read"]]
    engine.dispose()


def test_0056_writes_addresses_as_they_are_typed_now(database_url):
    """1.2.2 kept an address with the mark nobody sees that came with it from a mail; what is typed loses it now, and its
    person got in no more, nor did a reset find them."""
    now, no = "2026-12-24 00:00:00", "0" if database_url.startswith("sqlite") else "false"
    engine = sqlalchemy.create_engine(database_url)
    _migrate(database_url, command.upgrade, "0055")
    with engine.begin() as conn:
        for email in ("jan@example.com\u200b", "\u2060eva@example.com", "ada@example.com\u200b", "ada@example.com", "bob@example.com"):
            conn.execute(text("INSERT INTO users (email, name, instance_role, disabled, auth_source, created_at) "
                              f"VALUES (:email, 'A', 'member', {no}, 'local', '{now}')"), {"email": email})
    _migrate(database_url, command.upgrade, "0056")
    with engine.connect() as conn:  # one another account has already stays
        assert conn.execute(text("SELECT email FROM users ORDER BY id")).scalars().all() == [
            "jan@example.com", "eva@example.com", "ada@example.com\u200b", "ada@example.com", "bob@example.com"]
    engine.dispose()


def test_0056_keeps_what_the_steps_saved_before_did(database_url):
    """Review of the audit's changes: a webhook saved with the first switch for a token took every call after the update; a
    GET sent the body left in its field, Now wrote in the pattern left there."""
    from flowyard.db import Database
    from flowyard.models import Execution, WorkflowVersion
    from flowyard.webhook_auth import method_of
    from tests._world import build

    hooks = {"asked": ({"path": "a", "require_token": True}, "token"), "open": ({"path": "b", "require_token": False}, "none"),
             "newer": ({"path": "c", "require_token": True, "auth": "basic"}, "basic")}
    kept = {"get": {"method": "GET", "url": "http://a.example", "body": {"a": 1}}, "none": {"url": "http://a.example", "body": {"a": 1}},
            "post": {"method": "POST", "url": "http://a.example", "body": {"a": 1}}, "any": {"method": "{{ json.m }}", "body": {"a": 1}}}
    dates = {"now": {"operation": "now", "pattern": "%d"}, "add": {"operation": "add", "pattern": "%d"},
             "format": {"operation": "format", "pattern": "%d"}, "parse": {"operation": "parse", "pattern": "%d"}}
    flow = {"nodes": [*({"id": name, "type": "webhookTrigger", "params": params} for name, (params, _way) in hooks.items()),
                      *({"id": name, "type": "httpRequest", "params": params} for name, params in kept.items()),
                      *({"id": name, "type": "dateTime", "params": params} for name, params in dates.items()),
                      {"id": "odd", "type": "httpRequest", "params": None}], "edges": []}
    akamai = {name: {"action": "call", "method": name, "path": "/x", "body": {"a": 1}} for name in ("GET", "DELETE", "PUT")}
    flow["nodes"] += [{"id": f"akamai {name}", "type": "akamai", "params": params} for name, params in akamai.items()]
    _migrate(database_url, command.upgrade, "head")
    database = Database(database_url)
    _people, ids = build(database)
    with database.session() as db:
        for number, definition in enumerate((flow, {"nodes": "odd"}), 7):
            db.add(WorkflowVersion(workflow_id=ids["Invoices"], number=number, definition=definition))
        for status in ("waiting", "success"):
            db.add(Execution(workflow_id=ids["Invoices"], environment="uat", trigger_type="manualTrigger", start_node_id="m", status=status,
                             definition=flow, start_items=[]))
    database.dispose()

    def read(query):
        engine = sqlalchemy.create_engine(database_url)
        with engine.connect() as conn:
            found = [json.loads(one) if isinstance(one, str) else one for one in conn.execute(text(query)).scalars()]
        engine.dispose()
        return found

    _migrate(database_url, command.downgrade, "0055")
    _migrate(database_url, command.upgrade, "0056")
    after, odd = read("SELECT definition FROM workflow_versions WHERE number >= 7 ORDER BY number")
    params = {one["id"]: one["params"] for one in after["nodes"]}
    assert {name: method_of(params[name]) for name in hooks} == {name: way for name, (_params, way) in hooks.items()}
    assert not any("require_token" in params[name] for name in hooks) and odd == {"nodes": "odd"} and params["odd"] is None
    assert [name for name in kept if params[name].get("body")] == ["post", "any"]
    assert [name for name in dates if params[name].get("pattern")] == ["format", "parse"]
    assert [name for name in akamai if params[f"akamai {name}"].get("body")] == ["PUT"]
    assert read("SELECT definition FROM executions ORDER BY id") == [after, flow]  # one that waits goes on as it began


def test_0056_leaves_the_names_of_those_who_answered_a_request(database_url):
    """The page of a request, and the run's record, showed the e-mail of who answered to whoever else may answer."""
    from datetime import timedelta

    from flowyard.db import Database
    from flowyard.models import Workflow, utcnow
    from flowyard.runs import approvals, records
    from tests._engine import definition, edge, node
    from tests._world import build

    flow = definition([node("m", "manualTrigger", "Start"), node("a", "approval", "Approve", {"title": "Pay?"}, 200)], [edge("m", "a")])
    said = ["Ann (ann@example.com)", "Bo (the boss) (bo@example.com)", "Cy (away)", "link", None]
    _migrate(database_url, command.upgrade, "head")
    database = Database(database_url)
    people, ids = build(database)
    with database.session() as db:
        for by in said:
            run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat", trigger_type="manualTrigger",
                                 start_node_id="m", definition=flow, version_number=1, triggered_by=people["mia"].id)
            approvals.open(db, run.id, "a", mode="link", approvers=[], comment_on=False, valid_for=timedelta(hours=1),
                           remind_after=None, now=utcnow(), title="Pay?", text="")
            db.execute(text("UPDATE approvals SET answered_by = :by WHERE execution_id = :run"), {"by": by, "run": run.id})
        db.commit()
    database.dispose()
    _migrate(database_url, command.downgrade, "0055")
    _migrate(database_url, command.upgrade, "0056")
    engine = sqlalchemy.create_engine(database_url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT answered_by FROM approvals ORDER BY id")).scalars().all() == [
            "Ann", "Bo (the boss)", "Cy (away)", "link", None]
    engine.dispose()


def test_a_database_at_the_head_is_left_without_reading_the_migrations_again(database_url, monkeypatch):
    """The owner, 7. 12. (the suite was slow): a start of Flowyard, or a test, on a database already at the newest
    revision asks it its revision and goes on; the 49 migration files are read once a process."""
    from flowyard import dbmigrate

    dbmigrate.upgrade_to_head(database_url)
    monkeypatch.setattr(dbmigrate.command, "upgrade", lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("migrated again")))
    before, after = dbmigrate.upgrade_to_head(database_url)
    assert before == after == dbmigrate.head_revision()
