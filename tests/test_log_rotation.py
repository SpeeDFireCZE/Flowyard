# SPDX-License-Identifier: AGPL-3.0-or-later
"""The API's log and the audit put aside at their size or after so many days (plan 88; the owner, 26. 12. 2026): what goes and
what stays, and that nothing is lost on the way, wherever the server ends. The application log's own is in test_applog.py, the
pages in test_settings_log_rotation.py."""
from __future__ import annotations

import json
import os
import re
import stat
import threading
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, insert, select

from flowyard import api_keys, instance_settings, log_rotation, tasks
from flowyard.log_rotation import Asked, Rotation
from flowyard.models import ApiRequest, AuditEvent, LogFeed, User, utcnow
from flowyard.projects import Invalid
from flowyard.task_jobs import PARTS_FAILED, Tools
from tests._logs import Target, choose, kept
from tests._world import build, sign_in

NOW = datetime(2026, 12, 26, 2, 0, tzinfo=UTC)
LOGS = ("api", "audit")
FULL = OSError(28, "No space left on device")


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        db.query(AuditEvent).delete()
    return client, people, ids


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def write(client, name, *moments, **more):
    """A line of the log at each of the moments ("2026-10-03", with or without a time), which it can be told by."""
    with client.app.state.database.session() as db:
        for moment in moments:
            if name == "api":
                db.execute(insert(ApiRequest).values(at=at(moment), **{
                    "path": f"/api/v1/m={moment}", "key_name": "Grafana", "method": "GET", "status": 200, "client_ip": "192.0.2.4",
                    "duration_ms": 12, **more}))
            else:
                db.execute(insert(AuditEvent).values(at=at(moment), details={"via": f"m={moment}"}, **{"action": "user.logout", **more}))


def choose_rotation(client, name, *, mb=None, days=None, backups=5):
    chosen = Rotation(mb or days, "mb" if mb else "days", backups)
    with client.app.state.database.session() as db:
        instance_settings.set(db, log_rotation.KEYS[name], json.dumps(asdict(chosen)))


def rotate(client, name, now=NOW, asked=None, **chosen):
    """How many lines a look puts aside; with `chosen`, once the log is to rotate so (choose_rotation)."""
    app = client.app.state
    if chosen:
        choose_rotation(client, name, **chosen)
    return log_rotation.rotate(app.database, app.settings, name, now, asked)


def left(client, name):
    """The lines still in the log, but for what the rotation says itself."""
    with client.app.state.database.session() as db:
        if name == "api":
            return [path.partition("m=")[2] for path in db.scalars(select(ApiRequest.path).order_by(ApiRequest.id))]
        return [one.details["via"].partition("=")[2] for one in db.scalars(select(AuditEvent).order_by(AuditEvent.id)) if "via" in one.details]


def folder(client, name):
    return client.app.state.settings.data_dir / "logs" / name


def aside(client, name):
    """The lines of each older log, the oldest log first."""
    files = sorted(folder(client, name).iterdir()) if folder(client, name).is_dir() else []
    return [re.findall(r"m=([0-9T:-]+)", path.read_text()) for path in files]


def rotations(client):
    with client.app.state.database.session() as db:
        return [(one.actor_email, one.ip, one.details) for one in
                db.scalars(select(AuditEvent).where(AuditEvent.action == "log.rotated").order_by(AuditEvent.id))]


# --- when, and what goes ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", LOGS)
def test_after_so_many_days_everything_before_today_goes(world, name):
    client, _people, _ids = world
    write(client, name, "2026-12-16T23:59:59", "2026-12-20", "2026-12-25T23:59:59", "2026-12-26T00:00:00", "2026-12-26T01:30:00")
    assert rotate(client, name, days=11) == 0 and aside(client, name) == [] and len(left(client, name)) == 5
    assert rotate(client, name, days=10) == 3
    assert aside(client, name) == [["2026-12-16T23:59:59", "2026-12-20", "2026-12-25T23:59:59"]]
    assert left(client, name) == ["2026-12-26T00:00:00", "2026-12-26T01:30:00"]
    # the days count from then
    rotate(client, name, NOW + timedelta(days=9))
    assert len(left(client, name)) == 2 and len(aside(client, name)) == 1
    rotate(client, name, NOW + timedelta(days=10))
    assert left(client, name) == [] and [len(one) for one in aside(client, name)] == [3, 2]


@pytest.mark.parametrize("name", LOGS)
def test_a_log_is_put_aside_once_in_so_many_days_whatever_is_in_it(world, name):
    """One line with an old time, of a clock set back or one that had waited for its target, was enough for another rotation:
    of 30 older logs of a day each half were of the same days, and four such events pushed three years of the audit out."""
    client, _people, _ids = world
    for day in range(4):
        write(client, name, "2001-01-01", f"2026-12-{26 + day}T01:00:00")
        rotate(client, name, NOW + timedelta(days=day), days=2)
        rotate(client, name, NOW + timedelta(days=day, hours=5))
    assert [len(one) for one in aside(client, name)] == [1, 4]  # on the 26th and the 28th
    assert left(client, name) == ["2026-12-28T01:00:00", "2001-01-01", "2026-12-29T01:00:00"]


@pytest.mark.parametrize("name", LOGS)
def test_a_clock_that_was_ahead_once_does_not_stop_the_rotation(world, name):
    client, _people, _ids = world
    write(client, name, "2026-12-01")
    assert rotate(client, name, at("2099-01-01"), days=5) == 1
    write(client, name, "2026-12-02")
    assert rotate(client, name) == 1 and len(aside(client, name)) == 2


def test_a_day_is_one_of_the_instance_s_time_zone(world):
    client, _people, _ids = world
    with client.app.state.database.session() as db:
        instance_settings.set(db, instance_settings.TIME_ZONE_KEY, "Europe/Prague")
    write(client, "api", "2026-12-24T23:30:00", "2026-12-25T22:59:00", "2026-12-25T23:00:00")  # 25. 0:30, 25. 23:59, 26. 0:00
    assert rotate(client, "api", days=2) == 0
    assert rotate(client, "api", days=1) == 2 and left(client, "api") == ["2026-12-25T23:00:00"]


@pytest.mark.parametrize("name", LOGS)
def test_at_its_size_all_of_it_goes(world, name, monkeypatch):
    client, _people, _ids = world
    monkeypatch.setattr(log_rotation, "MB", 1000)
    write(client, name, *(f"2026-12-26T01:00:{second:02}" for second in range(8)))
    with client.app.state.database.session() as db:
        size = log_rotation.size(db, name)
    assert 500 < size < 1500
    assert rotate(client, name, mb=2) == 0
    write(client, name, *(f"2026-12-26T01:01:{second:02}" for second in range(24)))
    assert rotate(client, name) == 32 and left(client, name) == [] and [len(one) for one in aside(client, name)] == [32]


def test_the_size_counts_what_may_go(world, monkeypatch):
    client, _people, _ids = world
    monkeypatch.setattr(log_rotation, "MB", 1000)
    for name in LOGS:
        choose(client, name, kind="json")
        with client.app.state.database.session() as db:
            db.query(AuditEvent).delete()  # that it was chosen
        write(client, name, *(f"2026-12-26T01:00:{second:02}" for second in range(40)))
        table = log_rotation.STORED[name].table
        with client.app.state.database.session() as db:
            db.add(LogFeed(name=name, after_id=db.scalar(select(func.min(table.id)))))  # one of them was sent
        assert rotate(client, name, mb=2) == 0 and len(left(client, name)) == 40


@pytest.mark.parametrize("name", LOGS)
def test_at_the_size_itself(world, name, monkeypatch):
    client, _people, _ids = world
    write(client, name, "2026-12-26T01:00:00")
    for size, goes in ((3 * 2**20 - 1, 0), (3 * 2**20, 1)):
        monkeypatch.setattr(log_rotation, "size", lambda *_given, size=size: size)
        assert rotate(client, name, mb=3) == goes


def test_who_writes_much_pushes_no_older_audit_log_out(world, monkeypatch):
    """A stranger writes a refused sign-in for each name they make up, a member an event for each click: at its size the audit
    log was put aside every hour, and in a morning all that had happened before was gone."""
    client, _people, _ids = world
    monkeypatch.setattr(log_rotation, "MB", 1000)
    write(client, "audit", *(f"2026-12-26T01:{minute:02}:00" for minute in range(50)), action="user.login_failed")
    assert rotate(client, "audit", mb=2) == 0
    for hour in range(1, 30):  # a rotation at 3:00, and one after midnight
        write(client, "audit", *(f"2026-12-26T01:00:{second:02}" for second in range(30)))
        rotate(client, "audit", NOW + timedelta(hours=hour))
    assert len(aside(client, "audit")) == 2 and len(left(client, "audit")) == 50 + 30 * 7
    choose(client, "audit", kind="json")  # nor once they are sent on
    with client.app.state.database.session() as db:
        db.add(LogFeed(name="audit", after_id=10**6))
    rotate(client, "audit", NOW + timedelta(days=3))
    assert len(left(client, "audit")) == 50
    for hour in range(3):  # the API's log grows as fast as programs ask: nothing holds it
        write(client, "api", *(f"2026-12-26T01:00:{second:02}" for second in range(30)))
        assert rotate(client, "api", NOW + timedelta(hours=hour), mb=2) == 30


@pytest.mark.parametrize("name", LOGS)
def test_its_size_is_about_that_of_its_file(world, name):
    client, people, ids = world
    more = {"ip": "192.0.2.7", "actor_id": people["mia"].id, "actor_email": "mia@example.com", "target_type": "workflow",
            "target_id": str(ids["Invoices"])} if name == "audit" else {}
    write(client, name, *(f"2026-12-{day:02}T01:00:00" for day in range(1, 21)), **more)
    with client.app.state.database.session() as db:
        size = log_rotation.size(db, name)
    rotate(client, name, days=1)
    [file] = folder(client, name).iterdir()
    assert 0.7 < size / file.stat().st_size < 1.4


def test_short_and_long_lines_count_as_they_are(world):
    client, _people, _ids = world
    sizes = []
    for path in ("/x", f"/{'x' * 250}"):
        write(client, "api", "2026-12-01", path=path)
        with client.app.state.database.session() as db:
            sizes.append(log_rotation.size(db, "api"))
    assert sizes[1] == 2 * sizes[0] + 249


def test_as_they_come(world):
    """The audit stays whole until an admin wants otherwise; the API's log is kept no longer than the 30 days it was before."""
    client, _people, _ids = world
    with client.app.state.database.session() as db:
        assert [log_rotation.load(db, name) for name in log_rotation.KEYS] == \
            [Rotation(10, "mb", 5), Rotation(15, "days", 1), Rotation(None, "days", 12)]
    write(client, "audit", "2020-01-01")
    assert rotate(client, "audit") == 0 and left(client, "audit") == ["2020-01-01"]


@pytest.mark.parametrize("name", LOGS)
def test_rotate_now_takes_all_there_is_and_says_who_wanted_it(world, name):
    client, people, _ids = world
    write(client, name, "2026-12-01", "2026-12-26T01:59:00")
    asked = Asked(people["owner"].id, "192.0.2.9")
    assert rotate(client, name, asked=asked, backups=5) == 2 and left(client, name) == []
    [(who, ip, details)] = rotations(client)
    [file] = folder(client, name).iterdir()
    assert who == people["owner"].email and ip == "192.0.2.9" and details == {"log": name, "rows": 2, "file": file.name}


def test_a_log_that_only_says_it_was_rotated_is_left(world):
    client, people, _ids = world
    write(client, "audit", "2026-12-01")
    rotate(client, "audit", days=1)
    [(who, ip, _details)] = rotations(client)
    assert (who, ip) == (None, None)
    later = utcnow() + timedelta(days=400)
    assert rotate(client, "audit", later) == 0 and rotate(client, "audit", later, Asked(people["owner"].id, None)) == 0
    assert len(aside(client, "audit")) == 1 and len(rotations(client)) == 1
    write(client, "audit", f"{later:%Y-%m-%d}")
    assert rotate(client, "audit", later + timedelta(days=1)) == 2 and len(aside(client, "audit")) == 2


# --- the older ones ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", LOGS)
def test_its_file_is_the_download_for_its_owner_only(world, name):
    """Whole: the row is deleted, and what is hidden there would be gone for good. The download hides it."""
    client, people, ids = world
    secret = client.app.state.settings.secret_key
    write(client, name, "2026-12-02T08:15:00")
    if name == "audit":
        write(client, name, "2026-12-01", actor_id=people["mia"].id, target_type="workflow", target_id=str(ids["Invoices"]), ip="192.0.2.7")
        with client.app.state.database.session() as db:
            db.execute(insert(AuditEvent).values(at=at("2026-12-03"), action="settings.changed",
                                                 details={"url": f"https://x:{secret}@y", "name": "a\tb\n\ud83d"}))
    sign_in(client, people["owner"])
    head, *lines = client.get(f"/settings/log/{name}/download").text.splitlines()
    assert rotate(client, name, days=1) == len(lines)
    [path] = folder(client, name).iterdir()
    link = f"/settings/log/download?log={name}&file={path.name}"
    assert client.get(link).text.splitlines() == [head, *sorted(lines, key=lambda line: int(line.rsplit("\t", 1)[1]))]
    assert head.startswith("time (UTC)\t") and head.endswith("\tnumber")
    assert (secret in path.read_text()) == (name == "audit") and secret not in client.get(link).text
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_a_line_tells_apart_what_has_the_same_name(world):
    """The row is gone, so the file has its numbers: of the account, of the key; and the e-mail address of then."""
    client, people, _ids = world
    with client.app.state.database.session() as db:
        mia = db.get(User, people["mia"].id)
        key, _token = api_keys.create_service(db, db.get(User, people["owner"].id), name="CI", scopes=["*"])
        mia.name, mia.email, before = "Two\ttabs", "new@example.com", mia.email
        key_id = key.id
    write(client, "api", "2026-12-01", key_name="CI", key_id=key_id, owner_id=people["mia"].id)
    write(client, "api", "2026-12-02", key_name="CI")
    write(client, "audit", "2026-12-01", actor_id=people["mia"].id, actor_email=before)
    found = {}
    for name in LOGS:
        rotate(client, name, days=1)
        [path] = folder(client, name).iterdir()
        head, *lines = [line.split("\t") for line in path.read_text().splitlines()]
        found[name] = [dict(zip(head, line, strict=True)) for line in lines]
    first, second = found["api"]
    assert (first["key"], first["key id"], first["owner"], first["owner id"]) == ("CI", str(key_id), "Two tabs", str(people["mia"].id))
    assert (second["key"], second["key id"], second["owner"], second["owner id"]) == ("CI (revoked)", "", "", "")
    [event] = found["audit"]
    assert (event["who"], event["email"], event["who id"]) == ("Two tabs", before, str(people["mia"].id))


@pytest.mark.parametrize("name", LOGS)
def test_only_so_many_are_kept_and_nothing_else_is_touched(world, name):
    client, _people, _ids = world
    for month in range(1, 6):
        write(client, name, f"2026-{month:02}-01")
        rotate(client, name, at(f"2026-{month:02}-03"), days=1, backups=3)
    others = ("notes.txt", f"{name}-2026.txt", f"{name}-20269999-000000.txt", f"{'api' if name == 'audit' else 'audit'}-20260101-000000.txt")
    for other in others:
        (folder(client, name) / other).write_text("somebody's own")
    (folder(client, name) / "a folder").mkdir()
    os.symlink(folder(client, name) / "notes.txt", folder(client, name) / f"{name}-20260909-000000.txt")
    settings = client.app.state.settings
    assert [one.name for one in log_rotation.older(settings, name)] == [f"{name}-2026{month:02}03-000000.txt" for month in (5, 4, 3)]
    assert rotate(client, name, backups=1) == 0  # fewer from now on: also where nothing is to go
    [last] = log_rotation.older(settings, name)
    assert last.name == f"{name}-20260503-000000.txt" and last.size_bytes == (folder(client, name) / last.name).stat().st_size
    assert all((folder(client, name) / other).exists() for other in others)
    assert log_rotation.path_of(settings, name, last.name) == folder(client, name) / last.name
    for other in (*others, "a folder", f"{name}-20260909-000000.txt", f"../{name}/{last.name}", "", ".."):
        assert log_rotation.path_of(settings, name, other) is None


@pytest.mark.parametrize("name", LOGS)
def test_with_none_to_keep_the_lines_are_deleted(world, name):
    client, _people, _ids = world
    write(client, name, "2026-12-01", "2026-12-26T01:00:00")
    assert rotate(client, name, days=1, backups=0) == 1
    assert left(client, name) == ["2026-12-26T01:00:00"] and aside(client, name) == []
    assert [details for _who, _ip, details in rotations(client)] == [{"log": name, "rows": 1}]


def test_a_clock_set_back_does_not_make_the_new_one_the_oldest(world):
    client, people, _ids = world
    for moment in ("2026-12-01", "2026-12-02", "2025-01-01"):
        write(client, "api", moment)
        assert rotate(client, "api", at(moment) + timedelta(days=1), Asked(people["owner"].id, None), backups=2) == 1
    assert aside(client, "api") == [["2026-12-02"], ["2025-01-01"]]


# --- nothing is lost --------------------------------------------------------------------------------------------------

class Ended(BaseException):
    """The server goes away here."""


def end_at(monkeypatch, name, after=0):
    """The server ends as it calls this function of the module once more than `after` times."""
    real, calls = getattr(log_rotation, name), []

    def once(*given, **more):
        calls.append(1)
        if len(calls) > after:
            raise Ended
        return real(*given, **more)

    monkeypatch.setattr(log_rotation, name, once)


@pytest.mark.parametrize("name", LOGS)
def test_many_lines_and_those_written_meanwhile(world, name, monkeypatch):
    client, _people, _ids = world
    monkeypatch.setattr(log_rotation, "AT_ONCE", 7)
    real = log_rotation._write

    def meanwhile(*given):
        write(client, name, "2026-12-26T01:59:59", "2026-12-04")  # the second as one that was long in writing itself
        return real(*given)

    monkeypatch.setattr(log_rotation, "_write", meanwhile)
    days = [f"2026-12-{day:02}T{hour:02}:00:00" for day in range(1, 11) for hour in range(6)]
    write(client, name, *days)
    assert rotate(client, name, days=1) == 60
    assert left(client, name) == ["2026-12-26T01:59:59", "2026-12-04"] and aside(client, name) == [days]


@pytest.mark.parametrize("name", LOGS)
def test_a_file_that_cannot_be_written_leaves_the_lines(world, name, monkeypatch):
    client, _people, _ids = world
    write(client, name, "2026-12-01", "2026-12-02")

    def full(_file):
        raise FULL

    with monkeypatch.context() as disk:
        disk.setattr(log_rotation, "os", SimpleNamespace(**{**vars(os), "fsync": full}))
        with pytest.raises(OSError, match="No space left"):
            rotate(client, name, days=1)
    assert left(client, name) == ["2026-12-01", "2026-12-02"] and aside(client, name) == [] and rotations(client) == []
    assert rotate(client, name) == 2 and aside(client, name) == [["2026-12-01", "2026-12-02"]]


@pytest.mark.parametrize("name", LOGS)
@pytest.mark.parametrize(("where", "after"), [("_pending_set", 0), ("_finish", 1), ("on_the_disk", 0), ("_delete", 0), ("_delete", 1),
                                              ("_noted", 0), ("prune", 0)])
def test_a_server_that_ends_on_the_way_loses_nothing_and_writes_nothing_twice(world, name, where, after, monkeypatch):
    client, people, _ids = world
    monkeypatch.setattr(log_rotation, "AT_ONCE", 2)
    days = [f"2026-12-{day:02}" for day in range(1, 6)]
    write(client, name, *days)
    asked = Asked(people["owner"].id, None)
    with monkeypatch.context() as ending:
        end_at(ending, where, after)
        with pytest.raises(Ended):
            rotate(client, name, asked=asked, days=1)
    rotate(client, name)
    assert left(client, name) == [] and aside(client, name) == [days]
    assert [path.suffix for path in folder(client, name).iterdir()] == [".txt"]
    [(who, _ip, details)] = rotations(client)
    assert details["rows"] == 5 and (who == people["owner"].email or where == "_pending_set")  # as asked for, where it was known


def test_a_server_that_ended_as_it_wrote_leaves_no_half_a_file(world):
    client, _people, _ids = world
    folder(client, "api").mkdir(parents=True)
    (folder(client, "api") / "api-20261225-000000.txt.partial").write_text("half")
    assert rotate(client, "api") == 0 and list(folder(client, "api").iterdir()) == []


def test_a_torn_line_of_a_file_names_no_row(tmp_path):
    """Of the number 120 at its end a 1 was left: the row 1, which no file had, was deleted."""
    path = tmp_path / "api.txt"
    for torn in ("", "\t", "\t1", "\t12", "\t120"):
        path.write_text(f"time (UTC)\tnumber\n2026-12-01\t7\n2026-12-02{torn}")
        assert list(log_rotation._numbers_of(path)) == [[7]], torn


def test_what_is_finished_and_what_goes_now_are_said_together(world, monkeypatch):
    client, people, _ids = world
    write(client, "api", "2026-12-01", "2026-12-02")
    with monkeypatch.context() as ending:
        end_at(ending, "_finish", 1)
        with pytest.raises(Ended):
            rotate(client, "api", days=1)
    write(client, "api", "2026-12-03")
    assert rotate(client, "api", asked=Asked(people["owner"].id, None)) == 3
    assert aside(client, "api") == [["2026-12-01", "2026-12-02"], ["2026-12-03"]]


def test_a_file_s_name_is_on_the_disk_before_a_row_goes(world, monkeypatch):
    """Also when the server ended between the two."""
    client, _people, _ids = world
    write(client, "api", "2026-12-01")
    for first in (True, False):
        with monkeypatch.context() as ending:
            seen = []
            ending.setattr(log_rotation, "on_the_disk", lambda path, seen=seen: seen.append(sorted(one.name for one in path.iterdir())))
            end_at(ending, "_delete")
            with pytest.raises(Ended):
                rotate(client, "api", days=1)
        assert seen == [["api-20261226-020000.txt"]], first


def test_two_rotations_of_one_folder_wait_for_each_other(world, monkeypatch):
    """The lease of the task is the database's, and a start takes back that of its host's name: of two files made in one second
    the second took the place of the first."""
    client, people, _ids = world
    write(client, "api", "2026-12-01")
    first_writes, go_on, real = threading.Event(), threading.Event(), log_rotation._write

    def slow(path, lines):
        first_writes.set()
        assert go_on.wait(20)
        real(path, lines)

    monkeypatch.setattr(log_rotation, "_write", slow)
    choose_rotation(client, "api")
    asked = Asked(people["owner"].id, None)
    each = [threading.Thread(target=rotate, args=(client, "api", NOW, asked), daemon=True) for _ in range(2)]
    each[0].start()
    assert first_writes.wait(20)
    each[1].start()
    time.sleep(0.3)
    write(client, "api", "2026-12-02")  # for the second
    go_on.set()
    for one in each:
        one.join(20)
    assert aside(client, "api") == [["2026-12-01"], ["2026-12-02"]] and left(client, "api") == []


@pytest.mark.parametrize("name", LOGS)
def test_a_file_that_is_not_here_takes_no_line_with_it(world, name, monkeypatch):
    """Another server's, whose data folder is another one, or a database restored beside a new one."""
    client, _people, _ids = world
    write(client, name, "2026-12-01")
    with monkeypatch.context() as ending:
        end_at(ending, "_finish", 1)
        with pytest.raises(Ended):
            rotate(client, name, days=1)
    for path in folder(client, name).iterdir():
        path.unlink()
    assert rotate(client, name, backups=5) == 0 and left(client, name) == ["2026-12-01"]
    with client.app.state.database.session() as db:
        assert instance_settings.get(db, f"{log_rotation.KEYS[name]}.pending") is None  # nobody waits for it
    assert rotate(client, name, days=1) == 1 and left(client, name) == [] and aside(client, name) == [["2026-12-01"]]


@pytest.mark.parametrize("name", LOGS)
def test_what_waits_to_be_sent_on_stays(world, name):
    client, _people, _ids = world
    choose(client, name, kind="json")
    made, table = kept(client, name, Target()), ApiRequest if name == "api" else AuditEvent
    made.start()
    with client.app.state.database.session() as db:
        db.query(AuditEvent).delete()  # that it was chosen
        asked = Asked(db.scalar(select(User.id)), None)
    write(client, name, "2026-12-01", "2026-12-02")
    assert rotate(client, name, days=1) == 0 and rotate(client, name, asked=asked) == 0
    assert left(client, name) == ["2026-12-01", "2026-12-02"]
    made.look()
    assert rotate(client, name) == 2 and left(client, name) == []
    write(client, name, "2026-12-05", "2026-12-06")
    made.look()
    with client.app.state.database.session() as db:
        first = db.scalar(select(func.min(table.id)).where(table.at == at("2026-12-05")))
        db.get(LogFeed, name).left = [first, 999_999]  # one the target was busy with, and a number nobody saw
    assert rotate(client, name, asked=asked) >= 1 and left(client, name) == ["2026-12-05"]
    choose(client, name, on="")
    rotate(client, name, NOW + timedelta(days=1))
    assert left(client, name) == []


def test_the_api_s_log_waits_thirty_days_for_its_target_the_audit_for_ever(world):
    """A program writes as many requests as it likes: the log would grow for as long as the target is away."""
    client, _people, _ids = world
    for name in LOGS:
        choose(client, name, kind="json")
        kept(client, name, Target()).start()
        write(client, name, "2026-11-25", "2026-11-27")
        rotate(client, name, days=1)
    assert left(client, "api") == ["2026-11-27"] and left(client, "audit") == ["2026-11-25", "2026-11-27"]


def test_nothing_else_of_flowyard_asks_the_two_logs():
    """A save asked the audit log whether a person had turned the workflow off: put aside, it would have turned it on again."""
    asks = {str(path.relative_to("flowyard")) for path in Path("flowyard").rglob("*.py")
            if "migrations" not in path.parts and re.search(r"\b(AuditEvent|ApiRequest)\b", path.read_text(encoding="utf-8"))}
    assert asks == {"models/__init__.py", "models/audit.py", "models/api_keys.py", "audit.py", "audit_log.py", "api_log.py", "log_rotation.py",
                    "logship/rows.py"}


# --- the setting ------------------------------------------------------------------------------------------------------

def save(db, name, at, unit, backups):
    return log_rotation.save(db, name, {"at": at, "unit": unit, "backups": backups}, actor=None, ip=None)


def test_a_choice_is_kept_and_recorded_once(database):
    with database.session() as db:
        assert save(db, "audit", " 30 ", "days", "24") and not save(db, "audit", "30", "days", "24")
        assert log_rotation.load(db, "audit") == Rotation(30, "days", 24)
        assert save(db, "audit", "30", "mb", "24") and save(db, "audit", "", "mb", "5")
        assert log_rotation.load(db, "audit") == Rotation(None, "mb", 5)
        assert save(db, "audit", "", "days", "5")  # the unit of no number
        assert save(db, "audit", "1", "days", "5")
        assert log_rotation.load(db, "api") == log_rotation.DEFAULTS["api"]
        events = db.scalars(select(AuditEvent).where(AuditEvent.action == "log.rotation_changed").order_by(AuditEvent.id)).all()
        assert [one.details for one in events] == [
            {"log": "audit", "changes": {"rotates_at": {"from": "never", "to": "30 days"}, "older_kept": {"from": 12, "to": 24}}},
            {"log": "audit", "changes": {"rotates_at": {"from": "30 days", "to": "30 MB"}}},
            {"log": "audit", "changes": {"rotates_at": {"from": "30 MB", "to": "never"}, "older_kept": {"from": 24, "to": 5}}},
            {"log": "audit", "changes": {"rotates_at": {"from": "never", "to": "1 day"}}}]


@pytest.mark.parametrize("name", ["app", *LOGS])
@pytest.mark.parametrize(("typed", "field", "high"), [
    ({"at": "0", "unit": "mb"}, "at", 100), ({"at": "101", "unit": "mb"}, "at", 100), ({"at": "ten"}, "at", 365), ({"at": "0"}, "at", 365),
    ({"at": "366"}, "at", 365), ({"at": "1.5"}, "at", 365), ({"backups": "-1"}, "backups", 100), ({"backups": "101"}, "backups", 100),
    ({"backups": ""}, "backups", 100)])
def test_a_number_out_of_its_range_is_refused(database, name, typed, field, high):
    with database.session() as db, pytest.raises(Invalid) as refused:
        save(db, name, **{"at": "101", "unit": "days", "backups": "5", **typed})  # more days than MB may be
    assert [(one.field, one.values["high"]) for one in refused.value.problems] == [(field, high)]


def test_only_the_application_log_has_to_rotate(database):
    with database.session() as db:
        with pytest.raises(Invalid):
            save(db, "app", "", "days", "5")
        assert save(db, "api", "", "days", "5") and log_rotation.load(db, "api").at is None
        assert save(db, "app", "7", "weeks", "5")  # nobody's form sends it
        assert log_rotation.load(db, "app") == Rotation(7, "mb", 5)


# --- the task ---------------------------------------------------------------------------------------------------------

def run_task(client, asked=None):
    app = client.app.state
    assert tasks.run(app.database, app.settings, "log_rotation", tools=Tools(app.files, app.secret_box, asked or {}))
    with app.database.session() as db:
        return tasks.state(db, "log_rotation")


def test_the_task_looks_at_both(world):
    client, people, _ids = world
    for name in LOGS:
        write(client, name, "2026-01-01", "2026-01-02")
    state = run_task(client)
    assert (state["outcome"], state["values"]) == ("ok", {"count": 2, "api": 2, "audit": 0}) and left(client, "api") == [] and len(left(client, "audit")) == 2
    state = run_task(client, {"audit": Asked(people["owner"].id, None)})
    assert state["values"] == {"count": 3, "api": 0, "audit": 3} and left(client, "audit") == []  # with what the rotation of the API's log said
    assert run_task(client)["values"]["count"] == 0


def test_one_that_fails_does_not_keep_the_other_from_it(world, monkeypatch):
    client, _people, _ids = world
    real = log_rotation._write
    for name in LOGS:
        choose_rotation(client, name, days=1)
        write(client, name, "2026-01-01")

    def full(path, lines):
        if path.name.startswith("api"):
            raise FULL
        return real(path, lines)

    monkeypatch.setattr(log_rotation, "_write", full)
    state = run_task(client)
    assert (state["outcome"], state["message"], state["values"]) == ("failed", PARTS_FAILED, {"parts": "api"})
    assert left(client, "api") == ["2026-01-01"] and left(client, "audit") == []


def test_the_task_deletes_old_refused_sign_ins_as_before(world):
    """After how many days: test_sign_in_holds.py."""
    client, _people, _ids = world
    old = f"{utcnow() - timedelta(days=91):%Y-%m-%d}"
    write(client, "audit", old, action="user.login_failed")
    write(client, "audit", old)
    run_task(client)
    assert left(client, "audit") == [old] and aside(client, "audit") == []


def test_an_event_of_a_rotation_reads_as_one(world):
    client, people, _ids = world
    write(client, "api", "2026-12-01")
    rotate(client, "api", days=1)
    sign_in(client, people["owner"])
    page = client.get("/settings?section=log&log_kind=audit").text
    assert "Log rotated" in page and "log: api" in page and "Flowyard itself" in page
