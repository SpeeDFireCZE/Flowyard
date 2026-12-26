# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 77, task 4 (the owner, 11. 12. 2026): the backups go to the one place the admin chose (no copy left here), kept
there by Backups kept, encrypted with the backups' password when there is one; a failed upload keeps the backup in the
data folder and says so; the list, Download and Restore read the place."""
from __future__ import annotations

import base64
import dataclasses
import io
import json
import tarfile
import tempfile
import threading
from pathlib import Path

import pytest
from sqlalchemy import select

from flowyard import backup_remote, backups, instance_settings
from flowyard.backup_places import crypt
from flowyard.models import AuditEvent
from flowyard.task_jobs import JobFailed, Tools
from tests import test_backup_places
from tests._world import Beside
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login
from tests.test_backup_places import PASSWORD, USER, _Dav


@pytest.fixture
def dav():
    yield from test_backup_places.dav.__wrapped__()


def _place(client, address, **more):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    return client.post("/settings/backups/place", data={
        "csrf_token": form_token(client, "/settings?section=tasks"), "kind": "webdav", "webdav_address": address,
        "webdav_user": USER, "webdav_password": PASSWORD, **more})


def _backup(client):
    from flowyard import task_jobs

    return task_jobs.backup(client.app.state.database, client.app.state.settings,
                            Tools(client.app.state.files, client.app.state.secret_box))


def test_the_place_is_saved_its_secrets_kept_and_never_said(client, owner, dav):
    assert _place(client, dav).status_code == 303
    again = client.post("/settings/backups/place", data={  # the password left empty: the one kept stays
        "csrf_token": form_token(client, "/settings?section=tasks"), "kind": "webdav", "webdav_address": dav,
        "webdav_user": USER, "webdav_password": ""})
    assert again.status_code == 303
    with client.app.state.database.session() as db:
        place = backup_remote.place_of(db, client.app.state.secret_box)
        assert place.auth == (USER, PASSWORD)
        audits = db.scalars(select(AuditEvent.details).where(AuditEvent.action == "backups.place_changed")).all()
    page = client.get("/settings?section=tasks").text
    assert PASSWORD not in page and PASSWORD not in str(audits) and "WebDAV" in page


def test_backups_go_to_the_place_only_kept_there_and_encrypted(client, owner, dav):
    _place(client, dav, backups_password="tajne heslo")
    with client.app.state.database.session() as db:
        from flowyard import tasks

        chosen = tasks.schedule(db, "backup")
        tasks.save_schedule(db, "backup", {"on": "1" if chosen.on else "", "at": chosen.at, "every": chosen.every,
                                           "hours": str(chosen.hours), "days": str(chosen.days),
                                           "weekday": str(chosen.weekday), "keep": "1", "folder": "", "files": ""},
                            actor=None, ip=None)
    _backup(client)
    first = sorted(_Dav.files)
    import time

    time.sleep(1.1)  # a backup a second: another name
    _backup(client)
    kept = sorted(_Dav.files)
    assert len(first) == 2 and len(kept) == 2 and first != kept  # the newest (and its .json) only
    name = next(one for one in kept if not one.endswith(".json"))
    assert _Dav.files[name].startswith(crypt.MAGIC)  # encrypted before it left
    assert not list((client.app.state.settings.data_dir / "backups").glob("flowyard-*"))  # no copy here
    page = client.get("/settings?section=tasks").text
    assert f'data-backup="{name}"' in page
    answer = client.get(f"/settings/backups/{name}")  # downloaded decrypted
    with tarfile.open(fileobj=io.BytesIO(answer.content)) as archive:
        assert not archive.extractfile(name).read().startswith(crypt.MAGIC)


def test_a_failed_upload_keeps_the_backup_here(client, owner, dav):
    _place(client, "http://127.0.0.1:9/nobody/")
    with pytest.raises(JobFailed) as failed:
        _backup(client)
    assert failed.value.key == backup_remote.KEPT_HERE
    kept = (client.app.state.settings.data_dir / "backups").glob("flowyard-*")
    assert [one for one in kept if one.suffix != ".json"]  # SQLite's or PostgreSQL's


def test_a_restore_is_fetched_from_the_place(client, owner, dav, monkeypatch):
    from flowyard import restart

    monkeypatch.setattr(restart, "schedule", lambda app, delay=1.0: None)
    _place(client, dav, backups_password="heslo")
    _backup(client)
    name = next(one for one in _Dav.files if not one.endswith(".json"))
    answer = client.post(f"/settings/backups/{name}/restore", data={
        "csrf_token": form_token(client, "/settings?section=tasks"), "confirm": "1"})
    assert answer.status_code == 200
    asked = client.app.state.settings.data_dir / backups.PENDING_FILE

    fetched = json.loads(asked.read_text())["path"]
    assert fetched.endswith(name) and not crypt.is_encrypted(Path(fetched))


def test_a_download_that_cannot_be_packed_leaves_no_decrypted_copy(client, owner, dav, monkeypatch, tmp_path):
    _place(client, dav, backups_password="heslo")
    _backup(client)
    name = next(one for one in _Dav.files if not one.endswith(".json"))
    data = client.app.state.settings.data_dir
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    def full(*_args, **_named):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backups.tarfile.TarFile, "add", full)
    assert client.get(f"/settings/backups/{name}").status_code == 500
    assert not list(data.glob("flowyard-fetched-*")) and not list(tmp_path.glob("flowyard-download-*"))


def test_a_fetched_backup_goes_once_the_restore_is_done(client, owner, dav, monkeypatch, make_client):
    """Decrypted for the restore, the copy stayed in the data folder for good."""
    from flowyard import restart

    monkeypatch.setattr(restart, "schedule", lambda app, delay=1.0: None)
    _place(client, dav, backups_password="heslo")
    _backup(client)
    name = next(one for one in _Dav.files if not one.endswith(".json"))
    client.post(f"/settings/backups/{name}/restore", data={
        "csrf_token": form_token(client, "/settings?section=tasks"), "confirm": "1"})
    data = client.app.state.settings.data_dir
    assert list((data / backups.FETCHED).glob(f"*/{name}"))  # in a folder of its own
    again = make_client()  # the restart restores it
    with again.app.state.database.session() as db:
        assert '"outcome": "ok"' in instance_settings.get(db, backups.LAST_RESTORE_KEY)
    assert not (data / backups.FETCHED).exists()


def test_a_fetched_backup_that_is_refused_is_not_left_behind(client, owner, dav, monkeypatch):
    """Of another instance, or of a newer Flowyard: decrypted, it lay in the data folder until the next restore."""
    _place(client, dav, backups_password="heslo")
    _backup(client)
    name = next(one for one in _Dav.files if not one.endswith(".json"))

    def refused(*_given):
        raise backups.RestoreRefused(backups.OTHER_KEY, {"theirs": "a", "ours": "b"})

    monkeypatch.setattr(backups, "check", refused)
    answer = client.post(f"/settings/backups/{name}/restore", data={
        "csrf_token": form_token(client, "/settings?section=tasks"), "confirm": "1"})
    data = client.app.state.settings.data_dir
    assert answer.status_code == 422 and not (data / backups.PENDING_FILE).exists()
    assert [one for one in data.rglob("*") if one.is_file() and backups.FETCHED in str(one)] == []


def test_two_restores_from_the_place_at_once(client, owner, dav, monkeypatch):
    """One took the other's backup away, and answered 500."""
    from flowyard import restart

    monkeypatch.setattr(restart, "schedule", lambda app, delay=1.0: None)
    _place(client, dav, backups_password="heslo")
    _backup(client)
    name = next(one for one in _Dav.files if not one.endswith(".json"))
    fetch, both = backup_remote.fetch, threading.Barrier(2, timeout=10)

    def fetched(*given):
        both.wait()
        found = fetch(*given)
        both.wait()
        return found

    monkeypatch.setattr(backup_remote, "fetch", fetched)
    form = {"csrf_token": form_token(client, "/settings?section=tasks"), "confirm": "1"}

    two = [Beside(lambda: client.post(f"/settings/backups/{name}/restore", data=form).status_code) for _ in range(2)]
    for one in two:
        one.start()
    assert [(one.end(), one.gave) for one in two] == [(None, 200)] * 2
    waits = json.loads((client.app.state.settings.data_dir / backups.PENDING_FILE).read_text())
    assert Path(waits["path"]).exists()


def test_with_a_place_the_backups_made_here_are_kept_by_number_too(client, owner, dav):
    """Those before an update or a migration always stay in the data folder: with a place chosen nothing ever
    deleted the old ones."""
    _place(client, dav)
    settings, database = client.app.state.settings, client.app.state.database
    for _ in range(3):
        backups.make(settings, database, kind="before-update", folder=settings.data_dir / "backups")
    with database.session() as db:
        kept = backups.schedule(db)
        instance_settings.set(db, backups.SCHEDULE_KEY, json.dumps({**dataclasses.asdict(kept), "keep": 2}))
    _backup(client)
    assert len(backups.listing(settings.data_dir / "backups")) == 2


def test_the_backups_in_the_data_folder_stay_listed_and_usable(client, owner, dav, monkeypatch):  # review of 1.2.0, I4
    from flowyard import restart

    monkeypatch.setattr(restart, "schedule", lambda app, delay=1.0: None)
    _place(client, dav)
    here = backups.make(client.app.state.settings, client.app.state.database, kind="before_update",
                        folder=client.app.state.settings.data_dir / "backups")
    page = client.get("/settings?section=tasks").text
    assert f'data-backup="{here.name}"' in page and "data-backup-here" in page
    assert client.get(f"/settings/backups/{here.name}").status_code == 200
    answer = client.post(f"/settings/backups/{here.name}/restore", data={
        "csrf_token": form_token(client, "/settings?section=tasks"), "confirm": "1"})
    assert answer.status_code == 200
    import json

    asked = json.loads((client.app.state.settings.data_dir / backups.PENDING_FILE).read_text())["path"]
    assert asked == str(here.path)


def test_a_backup_sent_whose_old_ones_cannot_go_says_so_and_keeps_no_copy(client, owner, dav, monkeypatch):  # M2
    from flowyard.backup_places import PlaceFailed

    _place(client, dav)

    def refused(place, count):
        raise PlaceFailed("The place refused: {status}", status=403)

    monkeypatch.setattr(backup_remote, "keep", refused)
    with pytest.raises(JobFailed) as failed:
        _backup(client)
    assert failed.value.key == backup_remote.NOT_PRUNED
    assert any(not one.endswith(".json") for one in _Dav.files)  # it was sent
    assert not list((client.app.state.settings.data_dir / "backups").glob("flowyard-*"))  # no copy here


def test_a_kept_secret_can_be_removed_and_a_new_sas_drops_the_key(client, owner, dav):  # M3, and the hint (extra 2)
    _place(client, dav, backups_password="heslo")
    page = client.get("/settings?section=tasks").text
    assert "Optional: each backup is encrypted" in page  # the hint stays whole once a password is kept
    answer = client.post("/settings/backups/place", data={
        "csrf_token": form_token(client, "/settings?section=tasks"), "kind": "webdav", "webdav_address": dav,
        "webdav_user": USER, "webdav_password": "", "clear_backups_password": "1"})
    assert answer.status_code == 303
    with client.app.state.database.session() as db:
        assert backup_remote.password(db, client.app.state.secret_box) == ""
        assert "webdav_password" in backup_remote.has_secrets(db)  # the others stay
    # nobody's address: "acct" is somebody's account in Azure, or may be tomorrow, and each run of the tests called it
    azure = {"kind": "azure", "azure_account": "acct", "azure_container": "box", "azure_endpoint": "http://127.0.0.1:1"}
    client.post("/settings/backups/place", data={"csrf_token": form_token(client, "/settings?section=tasks"), **azure,
                                                 "azure_key": base64.b64encode(b"key-of-a-test").decode()})
    client.post("/settings/backups/place", data={"csrf_token": form_token(client, "/settings?section=tasks"), **azure,
                                                 "azure_sas": "sv=2021&sig=of-a-test"})
    with client.app.state.database.session() as db:
        kept = backup_remote.has_secrets(db)
    assert "azure_sas" in kept and "azure_key" not in kept



def test_with_a_password_a_backup_there_that_is_not_encrypted_is_refused(client, owner, dav):  # security review, 3
    import json

    _place(client, dav, backups_password="heslo")
    _backup(client)
    sent = next(one for one in _Dav.files if not one.endswith(".json"))
    forged = sent.replace(sent[9:17], "29991231")  # a newer one, as somebody who may write there would put it
    _Dav.files[forged] = b"SQLite format 3\x00 not encrypted"
    _Dav.files[f"{forged}.json"] = _Dav.files[f"{sent}.json"]
    answer = client.post(f"/settings/backups/{forged}/restore", data={
        "csrf_token": form_token(client, "/settings?section=tasks"), "confirm": "1"})
    assert answer.status_code in (404, 422)
    assert not (client.app.state.settings.data_dir / backups.PENDING_FILE).exists()
    assert client.get(f"/settings/backups/{forged}").status_code in (404, 422)
    del json


def test_a_name_never_leads_out_of_the_folder(tmp_path):  # GitHub's code scanning of 1.2.0
    assert backup_remote._inside(tmp_path, "flowyard-1.sqlite") == tmp_path.resolve() / "flowyard-1.sqlite"
    for name in ("../out.sqlite", "/etc/passwd", "a/../../b"):
        with pytest.raises(backups.RestoreRefused):
            backup_remote._inside(tmp_path, name)
