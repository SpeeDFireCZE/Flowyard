# SPDX-License-Identifier: AGPL-3.0-or-later
"""The runs' files in a backup (plan 41; the owner chose it on 4. 12.): with the schedule's switch, a
backup has <name>.files.tar beside it (files/ of the data folder); a restore puts them back as they were, after a
backup of the files that were there; Download gives them too; old backups without them restore as before."""
from __future__ import annotations

import io
import os
import stat
import tarfile

import pytest

from flowyard import backups, instance_settings
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login


def files_dir(client):
    return client.app.state.settings.data_dir / "files"


def put(client, relative, text):
    path = files_dir(client) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def tree(client):
    root = files_dir(client)
    return {str(path.relative_to(root)): path.read_text() for path in sorted(root.rglob("*")) if path.is_file()} \
        if root.exists() else {}


def with_files(client, on=True):
    import json
    from dataclasses import asdict

    with client.app.state.database.session() as db:
        chosen = backups.schedule(db)
        instance_settings.set(db, backups.SCHEDULE_KEY, json.dumps({**asdict(chosen), "files": on}))


def test_the_switch_puts_the_files_beside_the_backup(client, owner):
    put(client, "7/a.bin", "first")
    settings = client.app.state.settings
    plain = backups.make(settings, client.app.state.database, kind="manual")
    assert not backups.files_path(plain.path).exists() and not plain.meta.get("files")
    with_files(client)
    made = backups.make(settings, client.app.state.database, kind="manual")
    packed = backups.files_path(made.path)
    assert packed.exists() and stat.S_IMODE(packed.stat().st_mode) == 0o600 and made.meta["files"] is True
    with tarfile.open(packed) as archive:
        assert "7/a.bin" in archive.getnames()
    assert not list(made.path.parent.glob("*.partial"))


def test_a_file_gone_while_it_is_packed_leaves_the_backup_whole(client, owner, monkeypatch):
    """A run working at night downloads into .part files and the upkeep deletes old ones: the whole backup failed."""
    root = client.app.state.settings.data_dir / "files" / "7"
    root.mkdir(parents=True)
    for name in ("a", "b", "c", ".d.part"):
        (root / name).write_text(name)
    real = backups.tarfile.TarFile.gettarinfo

    def gone(self, name=None, *more, **named):
        if str(name).endswith("/b"):
            (root / "b").unlink()
        return real(self, name, *more, **named)

    monkeypatch.setattr(backups.tarfile.TarFile, "gettarinfo", gone)
    made = backups.make(client.app.state.settings, client.app.state.database, kind="manual", files=True)
    with backups.tarfile.open(backups.files_path(made.path)) as packed:
        assert packed.getnames() == ["7", "7/a", "7/c"]


def test_a_restore_puts_the_files_back(client, owner, make_client):
    with_files(client)
    put(client, "7/a.bin", "first")
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    put(client, "7/a.bin", "changed")
    put(client, "8/b.bin", "later")
    client.app.state.database.dispose()
    before = backups.restore(settings, made.path)
    again = make_client()
    assert tree(again) == {"7/a.bin": "first"}
    assert before.meta.get("files") is True  # what was there is in the backup made before the restore
    with tarfile.open(backups.files_path(before.path)) as archive:
        assert {"7/a.bin", "8/b.bin"} <= set(archive.getnames())


def test_a_file_two_runs_share_is_restored_to_both(client, owner, make_client):
    """A file given to a sub-workflow is a second name of the same bytes (files.give): the tar held it as a link, and the
    restore refused the whole backup (review of the audit's changes)."""
    put(client, "7/a.bin", "shared")
    root = files_dir(client)
    (root / "8").mkdir()
    os.link(root / "7" / "a.bin", root / "8" / "b.bin")
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual", files=True)
    client.app.state.database.dispose()
    backups.restore(settings, made.path)
    assert tree(make_client()) == {"7/a.bin": "shared", "8/b.bin": "shared"}


def test_a_backup_without_files_leaves_the_files(client, owner, make_client):
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    put(client, "9/c.bin", "kept")
    client.app.state.database.dispose()
    backups.restore(settings, made.path)
    assert tree(make_client()) == {"9/c.bin": "kept"}


def test_prune_deletes_the_files_too(client, owner):
    with_files(client)
    put(client, "1/x", "x")
    settings = client.app.state.settings
    first = backups.make(settings, client.app.state.database, kind="manual")
    backups.make(settings, client.app.state.database, kind="manual")
    assert backups.prune(first.path.parent, 1) == 1
    assert not backups.files_path(first.path).exists()


def test_download_gives_the_files_and_restores_them(client, owner, make_client):
    with_files(client)
    put(client, "7/a.bin", "first")
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    answer = client.get(f"/settings/backups/{made.name}")
    with tarfile.open(fileobj=io.BytesIO(answer.content)) as archive:
        assert sorted(archive.getnames()) == sorted([made.name, made.meta_path.name, f"{made.name}.files.tar"])
    downloaded = settings.data_dir.parent / f"{made.name}.tar"
    downloaded.write_bytes(answer.content)
    put(client, "7/a.bin", "changed")
    client.app.state.database.dispose()
    backups.restore(settings, downloaded)
    assert tree(make_client()) == {"7/a.bin": "first"}


@pytest.mark.parametrize("bad", ["../evil", "/abs", "link"])
def test_files_that_would_leave_the_folder_are_refused(client, owner, tmp_path, bad):
    with_files(client)
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    packed = backups.files_path(made.path)
    source = tmp_path / "member"
    source.write_text("evil")
    with tarfile.open(packed, "w") as archive:
        if bad == "link":
            info = tarfile.TarInfo("link")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            archive.addfile(info)
        elif bad == "/abs":
            info = tarfile.TarInfo("/abs")
            info.size = 4
            archive.addfile(info, io.BytesIO(b"evil"))
        else:
            archive.add(source, arcname=bad)
    put(client, "7/a.bin", "kept")
    client.app.state.database.dispose()
    with pytest.raises(backups.RestoreRefused):
        backups.restore(settings, made.path)
    assert (files_dir(client) / "7/a.bin").read_text() == "kept"


def test_the_switch_is_in_the_form(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=tasks").text
    assert 'name="files"' in page
    good = {"on": "1", "at": "02:30", "every": "day", "days": "2", "weekday": "0", "keep": "7", "folder": "",
            "files": "1"}
    answer = client.post("/settings/tasks/backup", data={"csrf_token": form_token(client, "/settings?section=tasks"),
                                                          **good})
    assert answer.status_code == 303
    with client.app.state.database.session() as db:
        assert backups.schedule(db).files is True
