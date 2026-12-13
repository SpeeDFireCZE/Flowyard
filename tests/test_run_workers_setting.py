# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 75, task 3 (the owner, 9. 12. 2026): how many runs at once is set in Settings → Runs, 1 to 256, and changed
while the server runs: more threads start at once, fewer end after their run (never cut); another server follows
the setting; FLOWYARD_WORKERS, when set, wins; only a few threads look for queued runs each poll."""
from __future__ import annotations

import dataclasses
import time

import pytest

from flowyard import config, instance_settings
from flowyard.files import DiskFileStore
from flowyard.runs import idle, queue, workers
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login
from tests import test_run_queue
from tests.test_run_queue import SLOW_FLOW, Slow, queued, status_of, wait_for
from tests.test_settings_runs import FIELDS


@pytest.fixture
def made(database):
    return test_run_queue.made.__wrapped__(database)


@pytest.fixture
def slow(monkeypatch):
    yield from test_run_queue.slow.__wrapped__(monkeypatch)


def alive(pool):
    return sorted(number for number, thread in pool.by_number.items() if thread.is_alive())


def until(test, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.02)
    return test()


def test_the_variable_wins_when_set_and_counts_to_256(tmp_path):
    base = {"FLOWYARD_DATA_DIR": str(tmp_path)}
    assert config.load_settings(base).workers is None  # Settings → Runs then
    assert config.load_settings({**base, "FLOWYARD_WORKERS": "200"}).workers == 200
    with pytest.raises(config.ConfigError):
        config.load_settings({**base, "FLOWYARD_WORKERS": "257"})


def test_without_the_variable_the_setting_counts(database, settings, tmp_path):
    loose = dataclasses.replace(settings, workers=None)
    assert workers.count_for(database, loose) == 4
    with database.session() as db:
        instance_settings.set(db, "runs.workers", "12")
        db.commit()
    assert workers.count_for(database, loose) == 12
    assert workers.count_for(database, settings) == settings.workers  # the variable (a test's 0) wins


def test_more_start_at_once_fewer_end_after_their_run_never_in_it(database, settings, tmp_path, made, slow):
    pool = workers.Workers(database, settings, DiskFileStore(tmp_path / "files"), count=1, poll=0.05)
    pool.start()
    try:
        pool.resize(5)
        assert until(lambda: alive(pool) == [0, 1, 2, 3, 4])
        pool.resize(2)
        assert until(lambda: alive(pool) == [0, 1])  # idle ones end at once
        run_id = queued(database, made, SLOW_FLOW)
        pool.wake()
        assert Slow.entered.wait(5)
        pool.resize(0)  # (the page's least is 1) every thread ends after its run, the run is not cut
        time.sleep(0.3)
        assert status_of(database, run_id).status == "running"
        Slow.go.set()
        assert wait_for(database, run_id, "success")
        assert until(lambda: alive(pool) == [])
        pool.resize(3)
        assert until(lambda: alive(pool) == [0, 1, 2])
    finally:
        pool.stop(grace=5)
    assert alive(pool) == []  # the stop sees the threads started later too


def test_only_the_scouts_look_each_poll(database, settings, tmp_path, monkeypatch):
    looked: dict[str, int] = {}
    real = queue.claim

    def counted(db, worker_id, now):
        number = worker_id.rsplit("-", 1)[1]
        looked[number] = looked.get(number, 0) + 1
        return real(db, worker_id, now)

    monkeypatch.setattr(queue, "claim", counted)
    pool = workers.Workers(database, settings, DiskFileStore(tmp_path / "files"), count=idle.SCOUTS + 4, poll=0.02)
    pool.start()
    try:
        time.sleep(0.6)
    finally:
        pool.stop(grace=5)
    looking = sorted(looked.values(), reverse=True)  # whichever idle threads scout (review of plans 74-75, M5)
    assert len([one for one in looking if one >= 5]) <= idle.SCOUTS and looking[idle.SCOUTS] <= 2, looked


def test_a_run_queued_while_only_others_wait_is_taken_at_once(database, settings, tmp_path, made, slow):
    """The scouts busy, a run queued and woken: one of the others takes it (a wake is never lost)."""
    pool = workers.Workers(database, settings, DiskFileStore(tmp_path / "files"), count=idle.SCOUTS + 1, poll=5)
    pool.start()
    try:
        time.sleep(0.2)
        run_id = queued(database, made)
        pool.wake()
        assert wait_for(database, run_id, "success", seconds=3)
    finally:
        pool.stop(grace=5)


def test_another_server_follows_the_setting(database, settings, tmp_path, monkeypatch):
    monkeypatch.setattr(workers, "FOLLOW_EVERY", 0.05)
    loose = dataclasses.replace(settings, workers=None)
    told = []
    pool = workers.Workers(database, loose, DiskFileStore(tmp_path / "files"), poll=0.02)
    pool.on_count = told.append
    pool.start()
    try:
        assert until(lambda: alive(pool) == [0, 1, 2, 3])
        with database.session() as db:
            instance_settings.set(db, "runs.workers", "6")
            db.commit()
        # the pool reports its count after it starts the threads: wait for both (GitHub's runner of 1.2.1 checked
        # between the two)
        assert until(lambda: alive(pool) == [0, 1, 2, 3, 4, 5] and told == [6])
    finally:
        pool.stop(grace=5)


def test_the_page_saves_the_count_and_applies_it(make_client, owner):
    client = make_client(workers=None)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=runs").text
    assert 'name="workers"' in page and 'max="256"' in page
    answer = client.post("/settings/runs", data={"csrf_token": form_token(client, "/settings?section=runs"),
                                                 **FIELDS, "workers": "7"})
    assert answer.status_code == 303
    assert client.app.state.workers.count == 7
    with client.app.state.database.session() as db:
        assert instance_settings.run_workers(db) == 7


def test_the_variable_set_the_page_shows_it_and_changes_nothing(client, owner):  # Review Focus 4
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=runs").text
    assert "FLOWYARD_WORKERS" in page
    answer = client.post("/settings/runs", data={"csrf_token": form_token(client, "/settings?section=runs"),
                                                 **FIELDS, "workers": "99"})
    assert answer.status_code == 303 and client.app.state.workers.count == 0  # the test's own 0
    with client.app.state.database.session() as db:
        assert instance_settings.run_workers(db) == 4


def test_a_count_postgresql_would_not_take_is_refused(make_client, owner, monkeypatch):
    from flowyard import db_pool

    client = make_client(workers=None)
    monkeypatch.setattr(db_pool, "server_room", lambda db: 30)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=runs")
    answer = client.post("/settings/runs", data={"csrf_token": token, **FIELDS, "workers": "40"})
    assert answer.status_code == 422 and 'id="field-workers"' in answer.text and "max_connections" in answer.text
    assert client.post("/settings/runs", data={"csrf_token": token, **FIELDS, "workers": "20"}).status_code == 303


# Review of plans 74-75 (I1, M4, M5, M9): resizes one at a time, the pool's room for threads still running, a number
# left while raised again started anew, the idle threads that scout whichever they are.
def live_threads(pool):
    return [thread for thread in pool.threads if thread.is_alive()]


def test_two_resizes_at_once_leave_one_thread_a_number(database, settings, tmp_path):
    import threading

    for _ in range(10):
        pool = workers.Workers(database, settings, DiskFileStore(tmp_path / "files"), count=1, poll=0.05)
        pool.start()
        try:
            gate = threading.Barrier(2)
            both = [threading.Thread(target=lambda: (gate.wait(), pool.resize(24))) for _ in range(2)]
            for one in both:
                one.start()
            for one in both:
                one.join()
            assert len(live_threads(pool)) == 24 and alive(pool) == list(range(24))
        finally:
            pool.stop(grace=5)
    assert len(pool.threads) <= 24  # the ended ones are let go (M9)


def test_a_number_left_while_raised_again_is_started(database, settings, tmp_path):
    pool = workers.Workers(database, settings, DiskFileStore(tmp_path / "files"), count=2, poll=0.01)
    pool.start()
    try:
        for _ in range(40):
            pool.resize(1)
            pool.resize(2)
        assert until(lambda: alive(pool) == [0, 1] and len(live_threads(pool)) == 2)
    finally:
        pool.stop(grace=5)


def test_the_pool_keeps_room_for_threads_still_running(database, settings, tmp_path, made, slow, monkeypatch):
    monkeypatch.setattr(workers, "FOLLOW_EVERY", 0.05)
    told = []
    pool = workers.Workers(database, settings, DiskFileStore(tmp_path / "files"), count=1, poll=0.05)
    pool.on_count = told.append
    pool.start()
    try:
        run_id = queued(database, made, SLOW_FLOW)
        pool.wake()
        assert Slow.entered.wait(5)
        pool.resize(0)
        assert told == []  # its thread still runs: the pool stays for one
        Slow.go.set()
        assert wait_for(database, run_id, "success")
        assert until(lambda: told == [0])  # once it ended
    finally:
        pool.stop(grace=5)


def test_a_run_of_another_server_is_taken_soon_while_the_first_threads_are_busy(database, settings, tmp_path, made,
                                                                                 slow):
    pool = workers.Workers(database, settings, DiskFileStore(tmp_path / "files"), count=idle.SCOUTS + 2,
                           poll=0.05)
    pool.start()
    try:
        busy = [queued(database, made, SLOW_FLOW) for _ in range(idle.SCOUTS)]
        pool.wake()
        assert until(lambda: all(status_of(database, one).status == "running" for one in busy))
        quick = queued(database, made)  # queued elsewhere: no wake here
        assert wait_for(database, quick, "success", seconds=3)
    finally:
        Slow.go.set()
        pool.stop(grace=5)


def test_a_thread_that_leaves_takes_no_wake(database, settings, tmp_path):
    pool = workers.Workers(database, settings, DiskFileStore(tmp_path / "files"), count=1, poll=0.05)
    pool.idle.woken = 1
    pool._wait_idle(3)  # a number past the count: it leaves the wake for another
    assert pool.idle.woken == 1


# Review of plans 74-75, M3: the room check only for a count that changed on a server the setting drives; a pool set by
# hand is checked on Settings → Database; PostgreSQL's own answer read for real.
def test_the_room_is_checked_only_for_a_count_that_changed(make_client, owner, monkeypatch):
    from flowyard import db_pool

    client = make_client(workers=None)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=runs")
    assert client.post("/settings/runs", data={"csrf_token": token, **FIELDS, "workers": "20"}).status_code == 303
    monkeypatch.setattr(db_pool, "server_room", lambda db: 10)  # the server shrank meanwhile
    assert client.post("/settings/runs", data={"csrf_token": token, **FIELDS, "workers": "20"}).status_code == 303
    refused = client.post("/settings/runs", data={"csrf_token": token, **FIELDS, "workers": "21"})
    assert refused.status_code == 422 and "each server" in refused.text


def test_a_fixed_server_checks_no_room(client, owner, monkeypatch):
    from flowyard import db_pool

    monkeypatch.setattr(db_pool, "server_room", lambda db: 1)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    answer = client.post("/settings/runs", data={"csrf_token": form_token(client, "/settings?section=runs"),
                                                 **FIELDS, "workers": "99"})
    assert answer.status_code == 303


def test_a_pool_set_by_hand_past_the_room_is_refused(database, monkeypatch):
    from flowyard import db_pool
    from flowyard.projects import Invalid

    monkeypatch.setattr(db_pool, "server_room", lambda db: 50)
    with database.session() as db:
        with pytest.raises(Invalid) as refused:
            db_pool.save(db, "60", True, workers=4, actor=None, ip=None)
        assert refused.value.problems[0].field == "pool_size"
        assert db_pool.save(db, "40", True, workers=4, actor=None, ip=None) == (40, True)


@pytest.mark.database
def test_postgresql_says_its_room(database):
    from flowyard import db_pool

    with database.session() as db:
        room = db_pool.server_room(db)
    assert (room is None) if database.backend == "sqlite" else (isinstance(room, int) and room > 0)


def test_a_number_too_long_is_refused_not_a_server_error(make_client, owner):  # security review of 1.1.2, M8
    client = make_client(workers=None)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=runs")
    for field in ("workers", "max_minutes"):
        answer = client.post("/settings/runs", data={"csrf_token": token, **FIELDS, "workers": "4", field: "9" * 5000})
        assert answer.status_code == 422 and f'id="field-{field}"' in answer.text, field
