# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 30, Task 5 (the owner, 3. 12.: when, how often, how many backups to keep and where; restore through
manage.py and the GUI): backups of the database made whole (.partial, then renamed; mode 600) with the encryption
key's id and the schema's revision beside them; a real restore into the live database on both databases, after a
backup of what is there; a backup of another key, another database or a newer Flowyard refused."""
from __future__ import annotations

import contextlib
import json
import stat
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from starlette.testclient import TestClient

from flowyard import backup_engines, backups, instance_settings, task_schedule
from flowyard.dbmigrate import head_revision
from flowyard.models import AuditEvent, Workflow
from flowyard.projects import Invalid
from flowyard.secret_box import SecretBox
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login
from tests.test_dbmove import throwaway_pg


def names(client):
    with client.app.state.database.session() as db:
        return sorted(db.scalars(select(Workflow.name)))


def add_workflow(client, owner, name):
    from flowyard import workflows

    with client.app.state.database.session() as db:
        workflows.create(db, db.merge(owner[0]), name=name)


def test_a_backup_is_whole_private_and_says_its_key_and_revision(client, owner):
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    assert made.path.exists() and made.path.parent == settings.data_dir / "backups"
    assert stat.S_IMODE(made.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(made.meta_path.stat().st_mode) == 0o600
    meta = json.loads(made.meta_path.read_text())
    assert meta["key_id"] == SecretBox.key_id(settings.encryption_key)
    assert meta["revision"] == head_revision() and meta["kind"] == "manual"
    assert meta["database"] == client.app.state.database.engine.dialect.name
    assert not list(made.path.parent.glob("*.partial"))
    assert [one.name for one in backups.listing(made.path.parent)] == [made.name]


def test_a_restore_brings_the_database_back(client, owner, make_client):
    """A real restore on both databases: what came after the backup is gone, what was before is back; the state
    before the restore is kept as a backup of its own."""
    add_workflow(client, owner, "Before")
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    add_workflow(client, owner, "After")
    assert names(client) == ["After", "Before"]
    client.app.state.database.dispose()
    backups.restore(settings, made.path)
    again = make_client()  # the server starts again on the restored database (and migrates it)
    assert names(again) == ["Before"]
    kinds = [one.meta["kind"] for one in backups.listing(made.path.parent)]
    assert sorted(kinds) == ["before-restore", "manual"]


def test_a_backup_of_another_key_database_or_newer_flowyard_is_refused(client, owner):
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    meta = json.loads(made.meta_path.read_text())
    for change in ({"key_id": "00000000"}, {"database": "other"}, {"revision": "9999"}):
        made.meta_path.write_text(json.dumps({**meta, **change}))
        with pytest.raises(backups.RestoreRefused):
            backups.restore(settings, made.path)
    assert len(backups.listing(made.path.parent)) == 1  # nothing was done: not even the backup before a restore


def test_only_the_newest_backups_are_kept(client, owner, tmp_path):
    settings = client.app.state.settings
    for _ in range(4):
        backups.make(settings, client.app.state.database, kind="scheduled")
    folder = settings.data_dir / "backups"
    newest = [one.name for one in backups.listing(folder)][:2]
    assert backups.prune(folder, keep=2) == 2
    assert [one.name for one in backups.listing(folder)] == newest
    assert not [path for path in folder.iterdir() if not path.name.startswith(tuple(newest))]


ZONE = ZoneInfo("Europe/Prague")


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=ZONE).astimezone(UTC)


@pytest.mark.parametrize(("every", "extra", "now", "slot"), [
    ("day", {}, "2026-12-03 02:59", "2026-12-02 03:00"),
    ("day", {}, "2026-12-03 03:00", "2026-12-03 03:00"),
    ("week", {"weekday": 0}, "2026-12-03 12:00", "2026-11-30 03:00"),      # Monday
    ("days", {"days": 3}, "2026-12-03 12:00", None),                       # a day whose number divides by 3
])
def test_the_last_moment_a_backup_was_due(every, extra, now, slot):
    schedule = task_schedule.Schedule(on=True, at="03:00", every=every, keep=7, folder="", **extra)
    found = task_schedule.last_slot(schedule, at(now), ZONE)
    if slot is None:
        day = found.astimezone(ZONE).date()
        assert day.toordinal() % 3 == 0 and found <= at(now) and at(now) - found < timedelta(days=3)
    else:
        assert found == at(slot)


def test_the_schedule_is_saved_within_its_ranges(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=tasks").text
    assert 'action="/settings/tasks/backup"' in page
    good = {"on": "1", "at": "02:30", "every": "week", "days": "2", "weekday": "6", "keep": "10", "folder": ""}
    answer = client.post("/settings/tasks/backup", data={"csrf_token": form_token(client, "/settings?section=tasks"),
                                                          **good})
    assert answer.status_code == 303
    with client.app.state.database.session() as db:
        assert backups.schedule(db) == task_schedule.Schedule(on=True, at="02:30", every="week", days=2, weekday=6, keep=10,
                                                        folder="")
    bad = {**good, "at": "25:00", "keep": "0", "folder": "relative/path"}
    refused = client.post("/settings/tasks/backup", data={"csrf_token": form_token(client, "/settings?section=tasks"),
                                                           **bad})
    assert refused.status_code == 422
    for field in ("at", "keep"):
        assert f'id="field-backup-{field}-error"' in refused.text
    assert 'id="field-backup-folder-error"' not in refused.text  # the folder last: made only for a form that holds
    refused = client.post("/settings/tasks/backup", data={"csrf_token": form_token(client, "/settings?section=tasks"),
                                                           **good, "folder": "relative/path"})
    assert refused.status_code == 422 and 'id="field-backup-folder-error"' in refused.text


def test_restore_from_settings_waits_for_the_restart(client, owner, make_client, monkeypatch):
    from flowyard import restart

    asked = []
    monkeypatch.setattr(restart, "schedule", lambda app, delay=1.0: asked.append(app))
    add_workflow(client, owner, "Before")
    made = backups.make(client.app.state.settings, client.app.state.database, kind="manual")
    add_workflow(client, owner, "After")
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=tasks")
    unconfirmed = client.post(f"/settings/backups/{made.name}/restore", data={"csrf_token": token})
    assert unconfirmed.status_code == 422 and not asked
    answer = client.post(f"/settings/backups/{made.name}/restore", data={"csrf_token": token, "confirm": "1"})
    assert answer.status_code == 200 and asked == [client.app]
    client.app.state.database.dispose()
    again = make_client()  # the restart: the restore runs before the database is opened
    assert names(again) == ["Before"]
    with again.app.state.database.session() as db:
        last = json.loads(instance_settings.get(db, backups.LAST_RESTORE_KEY))
    assert last["name"] == made.name and last["outcome"] == "ok"
    login(again, OWNER_EMAIL, OWNER_PASSWORD)
    shown = again.get("/settings?section=tasks").text
    assert "data-last-restore" in shown and made.name in shown and "badge-ok" in shown


def test_a_restore_that_could_not_be_recorded_is_not_done_later(client, owner, monkeypatch):
    """The person read "Try again in a moment", and weeks later an update's restart put the old backup over everything."""
    from flowyard import audit

    made = backups.make(client.app.state.settings, client.app.state.database, kind="manual")
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=tasks")

    def busy(*_given, **_more):
        raise OperationalError("INSERT", {}, Exception("database is locked"))

    monkeypatch.setattr(audit, "record", busy)
    quiet = TestClient(client.app, raise_server_exceptions=False, cookies=dict(client.cookies))
    assert quiet.post(f"/settings/backups/{made.name}/restore", data={"csrf_token": token, "confirm": "1"}).status_code == 503
    assert not (client.app.state.settings.data_dir / backups.PENDING_FILE).exists()


def test_a_backup_downloads_for_an_admin_only(client, owner):
    made = backups.make(client.app.state.settings, client.app.state.database, kind="manual")
    assert client.get(f"/settings/backups/{made.name}").status_code in (303, 401, 403)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    shown = client.get("/settings?section=tasks").text
    assert f'data-backup="{made.name}"' in shown and f'action="/settings/backups/{made.name}/restore"' in shown
    answer = client.get(f"/settings/backups/{made.name}")
    assert answer.status_code == 200 and "attachment" in answer.headers["content-disposition"]
    import io
    import tarfile

    with tarfile.open(fileobj=io.BytesIO(answer.content)) as archive:
        assert archive.extractfile(made.name).read() == made.path.read_bytes()
    assert client.get("/settings/backups/..%2Fencryption_key").status_code == 404
    assert client.get("/settings/backups/flowyard-20260101-000000.sqlite").status_code == 404


def test_manage_py_backs_up_and_restores(client, owner, monkeypatch, capsys):
    import manage

    settings = client.app.state.settings
    monkeypatch.setenv("FLOWYARD_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("FLOWYARD_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("FLOWYARD_ENCRYPTION_KEY", settings.encryption_key)
    add_workflow(client, owner, "Before")
    assert manage.main(["backup"]) == 0
    [made] = backups.listing(settings.data_dir / "backups")
    assert made.name in capsys.readouterr().out
    add_workflow(client, owner, "After")
    client.app.state.database.dispose()
    assert manage.main(["restore", str(made.path)]) == 1  # asks for --yes
    assert manage.main(["restore", str(made.path), "--yes"]) == 0
    assert names(client) == ["Before"]
    with client.app.state.database.session() as db:  # said in Settings and audited, as a restore from there
        assert json.loads(instance_settings.get(db, backups.LAST_RESTORE_KEY))["name"] == made.name
        assert db.scalar(select(AuditEvent.action).where(AuditEvent.action == "backups.restored"))


def test_manage_py_restores_into_a_new_server_s_empty_database(client, owner, monkeypatch, capsys, tmp_path):
    """Whose first server is just gone read that the empty database is damaged."""
    import manage

    settings, new = client.app.state.settings, tmp_path / "new"
    add_workflow(client, owner, "Before")
    made = backups.make(settings, client.app.state.database, kind="manual")
    here = contextlib.nullcontext(f"sqlite:///{new / 'flowyard.db'}") if settings.database_url.startswith("sqlite") else throwaway_pg()
    with here as empty:
        monkeypatch.setenv("FLOWYARD_DATA_DIR", str(new))
        monkeypatch.setenv("FLOWYARD_DATABASE_URL", empty)
        monkeypatch.setenv("FLOWYARD_ENCRYPTION_KEY", settings.encryption_key)
        assert manage.main(["restore", str(made.path), "--yes"]) == 0
        assert "Nothing was backed up before it" in capsys.readouterr().out
        with backups.Database(empty) as database, database.session() as db:
            assert db.scalars(select(Workflow.name)).all() == ["Before"]


def test_a_restore_that_fails_leaves_the_database_as_it_was(client, owner, monkeypatch):
    """Review C1: the restore is one transaction; when it fails nothing was dropped, nothing is empty."""
    from flowyard import backup_engines

    add_workflow(client, owner, "Before")
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    add_workflow(client, owner, "After")
    client.app.state.database.dispose()
    real = backup_engines.restore_script

    def broken(*arguments):
        script = real(*arguments)  # the SQL of the backup, then a statement that fails at its end
        with script.open("a") as end:
            end.write("\nSELECT 1/0;\n")
        return script

    monkeypatch.setattr(backup_engines, "restore_script", broken)
    monkeypatch.setattr(backup_engines, "sqlite_copy_back", lambda source, live: (_ for _ in ()).throw(
        backup_engines.BackupFailed(backup_engines.DAMAGED, {"output": "test"})))
    with pytest.raises(backups.BackupFailed):
        backups.restore(settings, made.path)
    assert names(client) == ["After", "Before"]


def test_a_sqlite_backup_reads_in_a_read_only_folder(client, owner, tmp_path):
    """Review M2: the copy is no WAL file, and the backup before a restore goes into the folder of the schedule."""
    import sqlite3

    if client.app.state.database.engine.dialect.name != "sqlite":
        pytest.skip("SQLite only")
    made = backups.make(client.app.state.settings, client.app.state.database, kind="manual")
    copy = sqlite3.connect(f"{made.path.as_uri()}?mode=ro", uri=True)
    try:
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] != "wal"
    finally:
        copy.close()


def test_a_damaged_live_sqlite_is_said_in_words(client, owner):
    """Review M3: a live database that cannot be read is BackupFailed, never a traceback; restore can go on without
    the backup before it."""
    if client.app.state.database.engine.dialect.name != "sqlite":
        pytest.skip("SQLite only")
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    client.app.state.database.dispose()
    from flowyard.backup_engines import sqlite_path

    live = sqlite_path(settings.database_url)
    live.write_bytes(b"not a database at all" * 100)
    with pytest.raises(backups.BackupFailed):
        backups.make(settings, backups.Database(settings.database_url), kind="manual", folder=made.path.parent)
    with pytest.raises(backups.BackupFailed):
        backups.restore(settings, made.path)
    backups.restore(settings, made.path, backup_first=False)


def test_a_pending_restore_waits_while_the_database_does_not_answer(client, owner, monkeypatch):
    """Review M4: the request stays for the next start; a finished restore's result survives a failed start."""
    from flowyard import dbmigrate

    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    backups.ask_restore(settings, backups.restorable(settings, client.app.state.database, made.path.parent, made.name))
    monkeypatch.setattr(dbmigrate, "connection_error", lambda url: OSError("down"))
    assert backups.apply_pending(settings) is None
    assert (settings.data_dir / backups.PENDING_FILE).exists()
    monkeypatch.undo()
    client.app.state.database.dispose()
    ended = backups.apply_pending(settings)
    assert ended["outcome"] == "ok" and (settings.data_dir / backups.RESULT_FILE).exists()
    backups.record_applied(client.app.state.database, settings.data_dir)
    assert not (settings.data_dir / backups.RESULT_FILE).exists()
    with client.app.state.database.session() as db:
        assert json.loads(instance_settings.get(db, backups.LAST_RESTORE_KEY))["name"] == made.name


def test_a_downloaded_backup_restores(client, owner, make_client):
    """Review I1: Download gives the backup with what it says of itself; manage.py restore takes that file."""
    import io
    import tarfile

    add_workflow(client, owner, "Before")
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    answer = client.get(f"/settings/backups/{made.name}")
    assert answer.status_code == 200 and f"{made.name}.tar" in answer.headers["content-disposition"]
    with tarfile.open(fileobj=io.BytesIO(answer.content)) as archive:
        assert sorted(archive.getnames()) == sorted([made.name, made.meta_path.name])
    downloaded = settings.data_dir.parent / f"{made.name}.tar"
    downloaded.write_bytes(answer.content)
    for one in backups.listing(made.path.parent):  # the data disk lost: only the download is left
        one.path.unlink()
        one.meta_path.unlink()
    add_workflow(client, owner, "After")
    client.app.state.database.dispose()
    backups.restore(settings, downloaded)
    assert names(make_client()) == ["Before"]


@pytest.mark.parametrize("members", [["../evil"], ["flowyard-20260101-000000.sqlite"], ["a", "b", "c"]])
def test_an_archive_that_is_no_backup_is_refused(client, owner, tmp_path, members):
    import tarfile

    path = tmp_path / "x.tar"
    with tarfile.open(path, "w") as archive:
        for name in members:
            source = tmp_path / "member"
            source.write_text("{}")
            archive.add(source, arcname=name)
    with pytest.raises(backups.RestoreRefused):
        backups.restore(client.app.state.settings, path)


def test_the_folder_is_checked_last_and_never_inside_flowyard(client, owner, tmp_path):
    """Review M8."""
    from pathlib import Path

    import flowyard

    with client.app.state.database.session() as db:
        wanted = tmp_path / "not-made"
        with pytest.raises(Invalid) as refused:
            backups.save_schedule(db, {"on": "1", "at": "99:00", "every": "day", "days": "2", "weekday": "0",
                                       "keep": "7", "folder": str(wanted)}, actor=None, ip=None)
        assert [one.field for one in refused.value.problems] == ["at"] and not wanted.exists()
        inside = Path(flowyard.__file__).resolve().parent / "static" / "backups"
        with pytest.raises(Invalid) as refused:
            backups.save_schedule(db, {"on": "1", "at": "03:00", "every": "day", "days": "2", "weekday": "0",
                                       "keep": "7", "folder": str(inside)}, actor=None, ip=None)
        assert [one.field for one in refused.value.problems] == ["folder"] and not inside.exists()


# Plan 31, Task 2: a backup before a migration and before an update.

def test_a_database_with_data_is_backed_up_once_before_its_migration(settings, database_url):
    from alembic import command

    from flowyard.db import Database
    from flowyard.dbmigrate import upgrade_to_head
    from tests.test_migrations import _migrate

    assert backups.before_migration(settings) is None  # an empty database: nothing to keep
    upgrade_to_head(database_url)
    assert backups.before_migration(settings) is None  # at this Flowyard's revision: nothing to migrate
    _migrate(database_url, command.downgrade, "0034")
    made = backups.before_migration(settings)
    assert made is not None and made.meta["kind"] == "before-migration" and made.meta["revision"] == "0034"
    assert backups.before_migration(settings) is None  # once per starting revision: a restart loop fills nothing
    upgrade_to_head(database_url)
    database = Database(database_url)
    try:
        assert [one.meta["kind"] for one in backups.listing(settings.data_dir / "backups")] == ["before-migration"]
    finally:
        database.dispose()


def test_a_failed_backup_before_a_migration_is_said_and_the_migration_goes_on(settings, database_url, monkeypatch,
                                                                            caplog):
    from alembic import command

    from flowyard.dbmigrate import upgrade_to_head
    from tests.test_migrations import _migrate

    upgrade_to_head(database_url)
    _migrate(database_url, command.downgrade, "0034")

    def broken(*_args, **_kwargs):
        raise backups.BackupFailed(backups.UNREADABLE, {"output": "disk full"})

    monkeypatch.setattr(backups, "make", broken)
    assert backups.before_migration(settings) is None
    assert "disk full" in caplog.text


def test_the_server_backs_up_before_it_migrates(settings, database_url, make_client):
    from alembic import command

    from flowyard.dbmigrate import upgrade_to_head
    from tests.test_migrations import _migrate

    upgrade_to_head(database_url)
    _migrate(database_url, command.downgrade, "0034")
    make_client()
    assert [one.meta["kind"] for one in backups.listing(settings.data_dir / "backups")] == ["before-migration"]


def test_an_update_s_backup_is_enough_before_its_migration(settings, database_url):
    """Review of plan 31, I5: one backup of a large database, not two."""
    from alembic import command

    from flowyard.db import Database
    from flowyard.dbmigrate import upgrade_to_head
    from tests.test_migrations import _migrate

    upgrade_to_head(database_url)
    _migrate(database_url, command.downgrade, "0034")
    database = Database(database_url)
    try:
        backups.make(settings, database, kind="before-update")
    finally:
        database.dispose()
    assert backups.before_migration(settings) is None


@pytest.mark.parametrize(("installed", "found", "words"), [
    ({}, None, "pg_dump is not installed here. Install postgresql-client-17: the database runs on PostgreSQL 17."),
    ({"16": 16}, None, "pg_dump here is of PostgreSQL 16, and the database runs on 17: an older one cannot back it up. Install postgresql-client-17."),
    ({"14": 14, "16": 16}, None, "pg_dump here is of PostgreSQL 16, and the database runs on 17: an older one cannot back it up. Install postgresql-client-17."),
    ({"16": 16, "17": 17, "18": 18}, "17", None), ({"16": 16, "18": 18}, "18", None)])
def test_which_pg_dump_backs_the_database_up_or_what_is_missing(monkeypatch, installed, found, words):
    """The owner's Ubuntu 24.04 has postgresql-client of version 16, the database was 17: "is not installed" was no help."""
    paths = {f"/usr/lib/postgresql/{name}/bin/pg_dump": major for name, major in installed.items()}
    monkeypatch.setattr(backup_engines.shutil, "which", lambda _name: next(iter(paths), None))
    monkeypatch.setattr(backup_engines.glob, "glob", lambda _pattern: list(paths))
    monkeypatch.setattr(backup_engines, "_major", paths.get)
    if found:
        assert backup_engines.pg_tool("pg_dump", 17) == f"/usr/lib/postgresql/{found}/bin/pg_dump"
        return
    with pytest.raises(backup_engines.BackupFailed) as refused:
        backup_engines.pg_tool("pg_dump", 17)
    assert refused.value.key.format(**refused.value.values) == words
