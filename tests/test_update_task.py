# SPDX-License-Identifier: AGPL-3.0-or-later
"""The check for updates as a task of Settings → Tasks (plan 43; TODO: "the daily check for updates as a task too"):
its schedule chooses when; its switch is Settings → Updates' Check daily (one switch, two places); run now or by the
schedule, it stores what GitHub said."""
from __future__ import annotations

from flowyard import instance_settings, tasks, updates


def test_the_switch_is_the_one_of_settings_updates(client):
    database = client.app.state.database
    with database.session() as db:
        assert tasks.schedule(db, "update_check").on is False
        instance_settings.set(db, updates.DAILY_KEY, "1")
        assert tasks.schedule(db, "update_check").on is True
        tasks.save_schedule(db, "update_check", {"on": "", "at": "05:30", "every": "day", "days": "2",
                                                 "weekday": "0", "hours": "1"}, actor=None, ip=None)
        assert instance_settings.get(db, updates.DAILY_KEY) == "0"
        chosen = tasks.schedule(db, "update_check")
        assert (chosen.on, chosen.at) == (False, "05:30")
        tasks.save_schedule(db, "update_check", {"on": "1", "at": "05:30", "every": "day", "days": "2",
                                                 "weekday": "0", "hours": "1"}, actor=None, ip=None)
        assert instance_settings.get(db, updates.DAILY_KEY) == "1"


def test_the_task_asks_github_and_stores_the_answer(client, monkeypatch):
    monkeypatch.setattr(updates, "_fetch", lambda repository, client: (200, [
        {"tag_name": "v9.9.0", "body": "", "html_url": "https://github.com/x/y", "published_at": ""}]))
    database, settings = client.app.state.database, client.app.state.settings
    assert tasks.run(database, settings, "update_check", owner_id="test")
    with database.session() as db:
        assert instance_settings.get(db, updates.LATEST_KEY) == "9.9.0"
        state = tasks.state(db, "update_check")
    assert state["outcome"] == "ok"


def test_a_failed_check_is_the_task_s_failure(client, monkeypatch):
    import httpx

    def refused(repository, client):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(updates, "_fetch", refused)
    database, settings = client.app.state.database, client.app.state.settings
    tasks.run(database, settings, "update_check", owner_id="test")
    with database.session() as db:
        assert tasks.state(db, "update_check")["outcome"] == "failed"


def test_no_thread_of_its_own_any_more():
    assert not hasattr(updates, "DailyChecker")
