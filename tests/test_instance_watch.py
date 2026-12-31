# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 55, Task 1 (spec 2026-12-06; the owner, 6. 12.): two more troubles of the instance told through its
notifications, as the five before them, once on a change: the data folder (and the backups' folder elsewhere)
running out of space, and a slow database (a probe every minute)."""
from __future__ import annotations

from collections import namedtuple
from datetime import timedelta

import pytest

from flowyard import maintenance, watch
from flowyard.models import NotificationState
from flowyard.notifications import events
from flowyard.runs import stuck
from tests.test_notification_events import sent  # noqa: F401 - the fixture

GB = watch.GB
Usage = namedtuple("Usage", "total used free")


def usage_of(free: dict[str, float], total: float = 100 * GB):
    """A disk_usage that answers `free` (bytes) for each folder; a folder missing from it cannot be read."""
    def usage(path):
        if str(path) not in free:
            raise OSError("No such file or directory")
        return Usage(total, total - free[str(path)], free[str(path)])
    return usage


@pytest.fixture(autouse=True)
def told_at_once(monkeypatch):
    monkeypatch.setattr(events, "CALM", timedelta(0))  # how long it works before that is told: the events' own tests


def state(client, key: str) -> bool | None:
    with client.app.state.database.session() as db:
        found = db.get(NotificationState, key)
        return None if found is None else found.failing


def test_a_step_left_behind_is_told_at_each_look(client, sent, monkeypatch):  # noqa: F811
    """Plan 98: as long as it is there; the step that returned meanwhile is not."""
    from tests._world import build

    monkeypatch.setattr(events, "CALM", timedelta(minutes=5))
    _people, ids = build(client.app.state.database)
    left = [stuck.Step(ids["Invoices"], 7, "Export"), stuck.Step(ids["Notes"], 8, "Mail"), stuck.Step(ids["Invoices"], 9, "Export")]
    watcher = watch.Watch(client.app.state.database, client.app.state.settings, probe=lambda: 0.01, stuck=lambda: left)
    for _look in range(3):
        watcher.round()
        events.flush()
    told = [text for title, text in sent if "got stuck" in title]
    assert len(told) == 2 and "Export" in told[0] and "Mail" in told[1]
    assert state(client, f"stuck:{ids['Invoices']}") is True and state(client, f"stuck:{ids['Notes']}") is True


def test_who_has_many_stuck_workflows_does_not_flood_the_admins(client, sent, monkeypatch):  # noqa: F811
    """A message came for each step, a hundred in one look, and a real alert waited behind them (security review of 30. 12. 2026)."""
    monkeypatch.setattr(events, "CALM", timedelta(minutes=5))
    left = [stuck.Step(workflow_id, workflow_id, "Export") for workflow_id in range(1000, 1100)]
    watcher = watch.Watch(client.app.state.database, client.app.state.settings, probe=lambda: 0.01, stuck=lambda: left)
    for _look in range(3):
        watcher.round()
        events.flush()
    assert len([title for title, _text in sent if "got stuck" in title]) == watch.MOST_STUCK == 5


def test_the_server_s_watch_knows_what_its_workers_left_behind(client, monkeypatch):
    from flowyard.web import create_app

    given = {}
    monkeypatch.setattr(watch, "Watch", lambda _database, _settings, **more: given.update(more))
    app = create_app(client.app.state.settings)
    assert given["stuck"] == app.state.workers.behind.steps
    app.state.database.dispose()


def look(client, usage, probe=lambda: 0.01) -> watch.Watch:
    watcher = watch.Watch(client.app.state.database, client.app.state.settings, usage=usage, probe=probe)
    watcher.round()
    events.flush()
    return watcher


def test_a_folder_below_either_limit_fails_and_recovers_only_above_the_margin(client, sent):  # noqa: F811
    data = str(client.app.state.settings.data_dir.resolve())
    key = f"disk:{data}"
    look(client, usage_of({data: 50 * GB}))
    assert state(client, key) is False and sent == []  # plenty: nothing to say
    look(client, usage_of({data: 9 * GB}))
    assert state(client, key) is True and len(sent) == 1 and data in sent[0][1] and "9.0 GB" in sent[0][1]
    look(client, usage_of({data: 11 * GB}))  # above 10 %, below the margin of 12 %: still failing, nothing new
    assert state(client, key) is True and len(sent) == 1
    look(client, usage_of({data: 13 * GB}))
    assert state(client, key) is False and len(sent) == 2
    look(client, usage_of({data: 1.5 * GB}, total=10 * GB))  # 15 % free, but under 2 GB
    assert state(client, key) is True and len(sent) == 3


def test_the_backups_folder_elsewhere_is_watched_too(client, sent, tmp_path):  # noqa: F811
    from flowyard import backups, instance_settings

    elsewhere = tmp_path / "backups-elsewhere"
    elsewhere.mkdir()
    with client.app.state.database.session() as db:
        chosen = backups.schedule(db)
        instance_settings.set(db, backups.SCHEDULE_KEY, __import__("json").dumps(
            {**chosen.__dict__, "folder": str(elsewhere)}))
        db.commit()
    data = str(client.app.state.settings.data_dir.resolve())
    look(client, usage_of({data: 50 * GB, str(elsewhere.resolve()): 1 * GB}))
    assert state(client, f"disk:{data}") is False and state(client, f"disk:{elsewhere.resolve()}") is True
    assert len(sent) == 1 and str(elsewhere.resolve()) in sent[0][1]


def test_a_folder_that_cannot_be_read_is_skipped_and_the_rest_goes_on(client, sent):  # noqa: F811
    look(client, usage_of({}), probe=lambda: 0.01)  # no folder answers: no crash, no message
    assert sent == []


def test_three_slow_probes_tell_and_three_quick_ones_recover(client, sent):  # noqa: F811
    data = str(client.app.state.settings.data_dir.resolve())
    roomy = usage_of({data: 50 * GB})
    watcher = watch.Watch(client.app.state.database, client.app.state.settings, usage=roomy, probe=lambda: 2.5)
    for count in range(3):
        watcher.round()
        events.flush()
        assert (state(client, "database") is True) == (count == 2)
    assert len(sent) == 1 and "2.5" in sent[0][1]
    watcher.probe = lambda: 0.05
    for count in range(3):
        watcher.round()
        events.flush()
        assert state(client, "database") is (count != 2)
    assert len(sent) == 2


def test_a_probe_that_cannot_connect_counts_as_slow(client, sent):  # noqa: F811
    def broken():
        raise RuntimeError("connection refused")

    data = str(client.app.state.settings.data_dir.resolve())
    watcher = watch.Watch(client.app.state.database, client.app.state.settings, usage=usage_of({data: 50 * GB}),
                          probe=broken)
    for _ in range(3):
        watcher.round()
    events.flush()
    assert state(client, "database") is True and "connection refused" in sent[0][1]


def test_nothing_is_looked_at_while_the_database_moves(client, sent):  # noqa: F811
    data = str(client.app.state.settings.data_dir.resolve())
    assert maintenance.try_begin(maintenance.MOVING)
    try:
        look(client, usage_of({data: 1 * GB}), probe=lambda: 9.0)
    finally:
        maintenance.end()
    assert sent == [] and state(client, f"disk:{data}") is None


def test_the_two_events_have_their_texts_and_variables():
    assert [name for name, _meaning, _example in events.EVENTS["disk"].variables] == ["folder", "free", "size", "time"]
    assert [name for name, _meaning, _example in events.EVENTS["database"].variables] == ["seconds", "error", "time"]
    assert watch.DEFAULTS == {"disk_percent": 10.0, "disk_gb": 2.0, "db_seconds": 2.0, "db_probes": 3}


def test_the_probe_runs_first_and_counts_when_the_database_cannot_be_read(client, sent):  # noqa: F811
    """Review of plans 55-59, Important 4: a full pool or a database that cannot be reached fails the watch's own
    reading of its limits too; the probe runs before it, with the limits it read last, so the trouble is told."""
    real = client.app.state.database

    class Unreadable:  # the watch's sessions fail, as with a full pool; the events' sender has its own database
        engine = real.engine

        @staticmethod
        def session():
            raise RuntimeError("QueuePool limit reached")

    def refused():
        raise RuntimeError("connection refused")

    watcher = watch.Watch(Unreadable(), client.app.state.settings, usage=usage_of({}), probe=refused)
    for _ in range(3):
        watcher.round()
    events.flush()
    assert state(client, "database") is True and "connection refused" in sent[0][1]
