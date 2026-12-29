# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 30, Task 5: Settings → Tasks: the instance's maintenance tasks (Backup the first), each due by its schedule,
one at a time across processes (a lease in the database), Run now, the last run, how it ended and what it said."""
from __future__ import annotations

import re
from datetime import timedelta
from types import SimpleNamespace

from flowyard import backups, task_schedule, tasks
from flowyard.models import utcnow
from tests._world import sign_in
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login


def test_a_task_runs_once_at_a_time(client, owner):
    database, now = client.app.state.database, utcnow()
    assert tasks.claim(database, "backup", "one", now)
    assert not tasks.claim(database, "backup", "two", now)  # another process, the same moment
    tasks.finish(database, "backup", "one", "ok", backups.MADE, {"name": "x"})
    assert tasks.claim(database, "backup", "two", now)
    # a lease left by a process that died ends by itself
    assert tasks.claim(database, "backup", "three", now + tasks.LEASE + timedelta(seconds=1))


def test_a_task_that_cannot_write_its_end_at_once_tries_again(client, owner, monkeypatch):
    """The database away for a moment as a task ended left its lease: the task ran nowhere for six hours."""
    from sqlalchemy.exc import OperationalError

    database, waits, real = client.app.state.database, [], tasks._write_end
    monkeypatch.setattr(tasks, "time", SimpleNamespace(sleep=waits.append))  # not everybody's: threads of others sleep too

    def away_twice(*given):
        if len(waits) < 2:
            raise OperationalError("UPDATE", {}, Exception("the server closed the connection"))
        real(*given)

    monkeypatch.setattr(tasks, "_write_end", away_twice)
    assert tasks.run(database, client.app.state.settings, "log_rotation")
    with database.session() as db:
        assert tasks.state(db, "log_rotation")["running"] is False and tasks.state(db, "log_rotation")["outcome"] == "ok"
    assert len(waits) == 2


def test_the_backup_task_makes_a_backup_prunes_and_says_so(client, owner):
    database, settings = client.app.state.database, client.app.state.settings
    with database.session() as db:
        backups.save_schedule(db, {"on": "1", "at": "03:00", "every": "day", "days": "2", "weekday": "0", "keep": "2",
                                   "folder": ""}, actor=None, ip=None)
    for _ in range(3):
        assert tasks.run(database, settings, "backup", owner_id="test")
    assert len(backups.listing(settings.data_dir / "backups")) == 2
    with database.session() as db:
        state = tasks.state(db, "backup")
    assert state["outcome"] == "ok" and state["last_ended_at"] is not None and not state["running"]


def test_a_task_is_due_after_its_slot_only(client, owner):
    database = client.app.state.database
    with database.session() as db:
        backups.save_schedule(db, {"on": "1", "at": "03:00", "every": "day", "days": "2", "weekday": "0", "keep": "7",
                                   "folder": ""}, actor=None, ip=None)
    now = utcnow()
    tasks.claim(database, "backup", "seen", now - timedelta(days=3))  # known since three days
    tasks.finish(database, "backup", "seen", "ok", backups.MADE, {})
    with database.session() as db:
        assert tasks.due(db, "backup", now)
    tasks.claim(database, "backup", "ran", now)
    tasks.finish(database, "backup", "ran", "ok", backups.MADE, {})
    with database.session() as db:
        assert not tasks.due(db, "backup", now + timedelta(minutes=1))
        backups.save_schedule(db, {"on": "", "at": "03:00", "every": "day", "days": "2", "weekday": "0", "keep": "7",
                                   "folder": ""}, actor=None, ip=None)
        assert not tasks.due(db, "backup", now + timedelta(days=2))  # turned off


def test_run_now_from_settings(client, owner, monkeypatch):
    started = []
    monkeypatch.setattr(tasks, "start_now", lambda database, settings, name, tools=None: started.append(name) or True)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    answer = client.post("/settings/tasks/backup/run",
                         data={"csrf_token": form_token(client, "/settings?section=tasks")})
    assert answer.status_code == 303 and started == ["backup"]
    assert "saved=task_started" in answer.headers["location"]


def test_a_restore_and_a_start_release_the_leases_and_sweep_partial_files(client, owner):
    """Review M1: a lease restored with the database, or left by this host's process before a restart."""
    database, settings = client.app.state.database, client.app.state.settings
    assert tasks.claim(database, "backup", tasks.owner_here(), utcnow())
    folder = settings.data_dir / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "flowyard-20260101-000000.sqlite.partial").write_text("half")
    tasks.release_own(database, settings)
    with database.session() as db:
        assert not tasks.state(db, "backup")["running"]
    assert not list(folder.glob("*.partial"))
    assert tasks.claim(database, "backup", "elsewhere:1:1", utcnow())
    tasks.release_own(database, settings)  # another host's lease stays
    with database.session() as db:
        assert tasks.state(db, "backup")["running"]
    backups.record_restore(database, {"name": "x", "at": utcnow().isoformat(), "outcome": "ok"})
    with database.session() as db:
        assert not tasks.state(db, "backup")["running"]


# Plan 31, Task 1: every maintenance job a task.

def test_every_maintenance_job_is_a_task_with_its_default_schedule(client):
    assert list(tasks.TASKS) == ["backup", "runs_upkeep", "trash", "log_rotation", "update_check", "ldap_accounts"]
    with client.app.state.database.session() as db:
        upkeep_schedule = tasks.schedule(db, "runs_upkeep")
        assert (upkeep_schedule.on, upkeep_schedule.every, upkeep_schedule.hours) == (True, "hours", 1)
        assert tasks.schedule(db, "log_rotation") == upkeep_schedule
        assert tasks.schedule(db, "backup") == backups.schedule(db)


def test_every_few_hours_counts_from_midnight():
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    zone = ZoneInfo("Europe/Prague")
    every_six = task_schedule.Schedule(on=True, at="00:00", every="hours", keep=7, folder="", hours=6)
    now = datetime(2026, 12, 4, 13, 20, tzinfo=zone).astimezone(UTC)
    assert task_schedule.last_slot(every_six, now, zone) == datetime(2026, 12, 4, 12, 0, tzinfo=zone).astimezone(UTC)
    assert task_schedule.next_slot(every_six, now, zone) == datetime(2026, 12, 4, 18, 0, tzinfo=zone).astimezone(UTC)


def test_each_job_runs_as_a_task_and_says_how_it_ended(client, owner):
    from datetime import timedelta as days_apart

    from flowyard.models import ApiRequest

    database, settings = client.app.state.database, client.app.state.settings
    with database.session() as db:
        db.add(ApiRequest(at=utcnow() - days_apart(days=400), key_name="old", method="GET", path="/x", status=200,
                          duration_ms=1))
    for name in ("runs_upkeep", "trash", "log_rotation"):
        assert tasks.run(database, settings, name, owner_id=f"test-{name}")
        with database.session() as db:
            assert tasks.state(db, name)["outcome"] == "ok", name
    with database.session() as db:
        assert db.query(ApiRequest).count() == 0


def test_a_task_s_schedule_is_saved_in_settings(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=tasks").text
    for name in tasks.TASKS:
        assert f'action="/settings/tasks/{name}"' in page and f'action="/settings/tasks/{name}/run"' in page
    token = form_token(client, "/settings?section=tasks")
    answer = client.post("/settings/tasks/runs_upkeep", data={"csrf_token": token, "on": "1", "every": "hours",
                                                              "hours": "3", "at": "00:00", "days": "2",
                                                              "weekday": "0"})
    assert answer.status_code == 303
    with client.app.state.database.session() as db:
        assert tasks.schedule(db, "runs_upkeep").hours == 3
    refused = client.post("/settings/tasks/runs_upkeep", data={"csrf_token": token, "on": "1", "every": "hours",
                                                               "hours": "30", "at": "00:00", "days": "2",
                                                               "weekday": "0"})
    assert refused.status_code == 422 and 'id="field-runs_upkeep-hours-error"' in refused.text
    assert client.post("/settings/tasks/nothing", data={"csrf_token": token}).status_code == 404


def test_a_task_s_card_shows_the_fields_of_its_how_often(client, owner):
    """The review of the GUI, 4. 12.: each field of a schedule says for which "how often" it is (fields-by-choice.js shows only
    those; without JavaScript all of them), and the day of a week is labelled as one."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=tasks").text
    for every in ("hours", "day days week", "days", "week"):
        assert f'data-shown-for="{every}"' in page
    assert re.search(r'<script src="/static/js/fields-by-choice\.js\?v=[0-9a-f]{12}" defer></script>', page)  # plan 52: versioned
    assert ">On the day<" in page


def test_the_page_can_ask_which_tasks_run_and_shows_how_one_ended(client, owner):
    """The owner, 28. 12.: after a backup started by hand the page went on saying Running until it was loaded again."""
    database = client.app.state.database
    login(client, OWNER_EMAIL, OWNER_PASSWORD)

    def asked():
        return client.get("/settings/tasks/running").json()

    assert asked() == {"running": []}
    assert tasks.claim(database, "backup", "a:1:1", utcnow()) and tasks.claim(database, "trash", "a:1:2", utcnow() - timedelta(days=1))
    assert asked() == {"running": ["backup"]}  # the other one's lease has run out
    page = client.get("/settings?section=tasks").text
    card = page.split('data-task="backup"')[1].split("</section>")[0]
    assert "data-task-running" in card and "Running" in card and "data-task-ended" not in card and page.count("data-task-running") == 1
    assert re.search(r'<script src="/static/js/tasks\.js\?v=[0-9a-f]{12}" defer></script>', page) and "data-backups" in page
    tasks.finish(database, "backup", "a:1:1", "failed", tasks.TASK_FAILED, {})
    card = client.get("/settings?section=tasks").text.split('data-task="backup"')[1].split("</section>")[0]
    # what the script says in a toast once it has ended
    ended = card.split("<template data-task-ended>")[1].split("</template>")[0]
    assert asked() == {"running": []} and "data-task-running" not in card
    assert 'data-level="error"' in ended and "Backup: it failed." in " ".join(ended.split()) and "The task failed; see the log." in ended


def test_a_run_cut_by_a_restart_is_not_said_to_be_done(client, owner):
    """Whoever waits for its end is told so, not how the run before it ended."""
    database, settings = client.app.state.database, client.app.state.settings
    assert tasks.run(database, settings, "trash") and tasks.claim(database, "trash", tasks.owner_here(), utcnow() + timedelta(seconds=1))
    tasks.release_own(database, settings)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    card = client.get("/settings?section=tasks").text.split('data-task="trash"')[1].split("</section>")[0]
    ended = card.split("<template data-task-ended>")[1].split("</template>")[0]
    assert 'data-level="error"' in ended and "Empty the trash: it did not finish, Flowyard stopped meanwhile." in ended and "done" not in ended


def test_the_list_of_the_backups_says_which_were_made_by_hand(client, owner):
    """28. 12.: one of Back up now said By the schedule."""
    database, settings = client.app.state.database, client.app.state.settings
    assert tasks.start_now(database, settings, "backup", wait=60) and tasks.run(database, settings, "backup")
    assert sorted(one.meta["kind"] for one in backups.listing(settings.data_dir / "backups")) == ["manual", "scheduled"]
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=tasks").text
    assert page.count(">By hand<") == 1 and page.count(">By the schedule<") == 1


def test_only_an_admin_of_the_instance_asks_which_tasks_run(world):
    client, people, _ids = world
    assert client.get("/settings/tasks/running").status_code in (303, 401)
    sign_in(client, people["mia"])
    assert client.get("/settings/tasks/running").status_code == 403
    sign_in(client, people["admin"])
    assert client.get("/settings/tasks/running").status_code == 200
