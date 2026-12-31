# SPDX-License-Identifier: AGPL-3.0-or-later
"""The queue of runs and its workers (design of runs, B5; plan 12, Task 5): one claim per run, steps
written as they finish, a lease that a restart turns into an interrupted run, cancelling and the
deadline."""
from __future__ import annotations

import threading
import time
from datetime import timedelta
from typing import ClassVar

import pytest
from sqlalchemy import select

from flowyard import instance_settings, nodes, workflows
from flowyard.files import DiskFileStore
from flowyard.models import Execution, ExecutionStep, Workflow, utcnow
from flowyard.nodes.base import NodeType
from flowyard.runs import queue, records, workers
from tests._engine import definition, edge, fields, node
from tests._world import add_user

FLOW = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("x", "1")), 200)],
                  [edge("m", "s")])


class Slow(NodeType):
    """A step that waits until the test lets it go (a test-only type)."""
    type = "slowStep"
    label = "Slow"
    group = "action"
    params: ClassVar[list] = []
    entered: ClassVar[threading.Event] = threading.Event()
    go: ClassVar[threading.Event] = threading.Event()

    @classmethod
    def run_item(cls, ctx, index, item):
        Slow.entered.set()
        Slow.go.wait(10)
        return [item]


SLOW_FLOW = definition([node("m", "manualTrigger", "Start"), node("w", "slowStep", "Slow", x=200),
                        node("s", "set", "Set", fields(("x", "1")), 400)], [edge("m", "w"), edge("w", "s")])


@pytest.fixture
def slow(monkeypatch):
    monkeypatch.setitem(nodes.REGISTRY, "slowStep", Slow)
    Slow.entered.clear()
    Slow.go.clear()
    yield
    Slow.go.set()


@pytest.fixture
def made(database):
    with database.session() as db:
        user = add_user(db, "Quinn", "member")
        workflow = workflows.create(db, user, name="Queue")
        return user, workflow.id


def queued(database, made, flow=FLOW):
    user, workflow_id = made
    with database.session() as db:
        return records.create(db, workflow=db.get(Workflow, workflow_id), environment="uat",
                              trigger_type="manualTrigger", start_node_id="m", definition=flow, version_number=None,
                              triggered_by=user.id).id


@pytest.fixture
def pool(database, settings, tmp_path):
    started = []

    def make(count=1):
        made_pool = workers.Workers(database, settings, DiskFileStore(tmp_path / "files"), count=count, poll=0.05)
        made_pool.start()
        started.append(made_pool)
        return made_pool

    yield make
    for made_pool in started:
        made_pool.stop(grace=5)
        ending = [one for one in threading.enumerate() if one.name == "flowyard-runs-let-go"]  # they write the ends of stuck runs (runs/stuck.py)
        for thread in [*made_pool.behind.threads, *ending]:
            thread.join(10)  # the tables are emptied next, and PostgreSQL would find the two waiting for each other


def status_of(database, run_id):
    with database.session() as db:
        return db.get(Execution, run_id)


def wait_for(database, run_id, *statuses, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        run = status_of(database, run_id)
        if run.status in statuses:
            return run
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} stayed {status_of(database, run_id).status}")


def steps_of(database, run_id):
    with database.session() as db:
        return db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run_id)
                          .order_by(ExecutionStep.position)).all()


def test_two_workers_claim_one_queued_run_once(database, made):
    run_id = queued(database, made)
    barrier, got = threading.Barrier(2), []

    def claim(worker):
        barrier.wait()
        with database.session() as db:
            got.append(queue.claim(db, worker, utcnow()))

    threads = [threading.Thread(target=claim, args=(name,)) for name in ("w1", "w2")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert sorted(got, key=str) == sorted([run_id, None], key=str)
    run = status_of(database, run_id)
    assert run.status == "running" and run.worker_id in ("w1", "w2") and run.lease_until > utcnow()


def test_a_worker_runs_a_queued_run_to_its_end(database, made, pool):
    run_id = queued(database, made)
    pool().wake()
    run = wait_for(database, run_id, "success", "error")
    assert (run.status, run.error_message) == ("success", None) and run.duration_ms is not None
    assert [(step.node_name, step.status) for step in steps_of(database, run_id)] == [("Start", "success"),
                                                                                       ("Set", "success")]
    assert steps_of(database, run_id)[1].outputs == {"main": [{"json": {"x": "1"}}]}


def test_steps_are_written_as_they_finish(database, made, pool, slow):
    run_id = queued(database, made, SLOW_FLOW)
    pool().wake()
    assert Slow.entered.wait(10)
    assert status_of(database, run_id).status == "running"
    assert [step.node_name for step in steps_of(database, run_id)] == ["Start"]
    Slow.go.set()
    assert wait_for(database, run_id, "success").status == "success"


def test_a_restart_turns_a_run_with_an_old_lease_into_an_interrupted_one(database, made):
    """Review Focus 2."""
    run_id = queued(database, made)
    with database.session() as db:
        queue.claim(db, "gone", utcnow() - timedelta(minutes=5))
        records.add_step(db, run_id, {"position": 0, "node_id": "m", "node_name": "Start", "node_type": "manualTrigger",
                                      "status": "success", "started_at": utcnow(), "finished_at": utcnow(),
                                      "duration_ms": 0, "input": [], "input_count": 0, "input_shown": 0,
                                      "outputs": {"main": []}, "output_counts": {"main": 0},
                                      "outputs_shown": {"main": 0}, "error": None})
    with database.session() as db:
        assert len(queue.recover(db, utcnow())) == 1
    run = status_of(database, run_id)
    assert (run.status, run.error_message, run.finished_at is not None) == ("error", queue.INTERRUPTED, True)
    assert [step.node_name for step in steps_of(database, run_id)] == ["Start"]


def test_a_lease_is_renewed_only_by_its_worker(database, made):
    run_id = queued(database, made)
    with database.session() as db:
        queue.claim(db, "w1", utcnow())
    later = utcnow() + timedelta(seconds=30)
    with database.session() as db:
        assert queue.renew(db, run_id, "w2", later) is False
        assert queue.renew(db, run_id, "w1", later) is True
    assert status_of(database, run_id).lease_until > later


def test_a_stop_ends_what_does_not_finish_and_the_late_end_changes_nothing(database, made, pool, slow):
    run_id = queued(database, made, SLOW_FLOW)
    running = pool()
    running.wake()
    assert Slow.entered.wait(10)
    running.stop(grace=0.2)
    run = status_of(database, run_id)
    assert (run.status, run.error_message) == ("error", queue.INTERRUPTED)
    Slow.go.set()
    time.sleep(0.3)
    assert status_of(database, run_id).error_message == queue.INTERRUPTED


def test_cancel_of_a_queued_and_of_a_running_run(database, made, pool, slow):
    first = queued(database, made)
    with database.session() as db:
        assert queue.cancel(db, first, utcnow()).status == "canceled"
    run_id = queued(database, made, SLOW_FLOW)
    pool().wake()
    assert Slow.entered.wait(10)
    with database.session() as db:
        assert queue.cancel(db, run_id, utcnow()).cancel_requested is True
    time.sleep(0.2)  # the heartbeat reads the request
    Slow.go.set()
    run = wait_for(database, run_id, "canceled", "success", "error")
    assert run.status == "canceled"
    assert [step.node_name for step in steps_of(database, run_id)] == ["Start", "Slow"]


def test_a_run_stops_at_its_deadline(database, made, pool, slow, monkeypatch):
    monkeypatch.setattr(workers, "SECONDS_A_MINUTE", 0.05)
    with database.session() as db:
        instance_settings.set(db, "runs.max_minutes", "2")
    run_id = queued(database, made, SLOW_FLOW)
    pool().wake()
    assert Slow.entered.wait(10)
    time.sleep(0.2)
    Slow.go.set()
    run = wait_for(database, run_id, "error", "success")
    assert (run.status, run.error_message, run.error_values) == ("error", "The run took longer than {minutes} minutes.",
                                                                 {"minutes": 2})


def test_the_number_of_workers_comes_from_the_environment(tmp_path):
    from flowyard.config import load_settings

    base = {"FLOWYARD_DATA_DIR": str(tmp_path)}
    assert load_settings(base).workers is None  # unset: Settings → Runs, 4 by default (plan 75)
    assert load_settings({**base, "FLOWYARD_WORKERS": "12"}).workers == 12


class Tick(NodeType):
    """A quick step for many items (a test-only type)."""
    type = "tickStep"
    label = "Tick"
    group = "action"
    params: ClassVar[list] = []

    @classmethod
    def run_item(cls, ctx, index, item):
        Slow.entered.set()
        time.sleep(0.002)
        return [item]


TICK_FLOW = definition([node("m", "manualTrigger", "Start"), node("t", "tickStep", "Tick", x=200)], [edge("m", "t")])


@pytest.mark.parametrize("attempt", range(3))
def test_a_stop_whose_grace_runs_out_ends_a_busy_run_as_interrupted(database, made, pool, slow, monkeypatch, attempt):
    """Review of plan 12, I1: the walk saw the stop first and its end ("canceled") went over the
    interrupt; one conditional write each, the interrupt before the stop is passed on."""
    monkeypatch.setitem(nodes.REGISTRY, "tickStep", Tick)
    user, workflow_id = made
    with database.session() as db:
        run_id = records.create(db, workflow=db.get(Workflow, workflow_id), environment="uat",
                                trigger_type="manualTrigger", start_node_id="m", definition=TICK_FLOW,
                                version_number=None, triggered_by=user.id, start_items=[{"json": {}}] * 5000).id
    running = pool()
    running.wake()
    assert Slow.entered.wait(10)
    running.stop(grace=0.1)
    time.sleep(0.3)
    run = status_of(database, run_id)
    assert (run.status, run.error_message) == ("error", queue.INTERRUPTED)


def test_a_queued_run_of_a_workflow_in_the_trash_is_canceled_not_run(database, made):
    """Review of plan 13, I1: whatever queued it, a run whose workflow is in the trash never runs."""
    _user, workflow_id = made
    run_id = queued(database, made)
    later = queued(database, made)
    with database.session() as db:
        db.get(Workflow, workflow_id).deleted_at = utcnow()  # as if the trash came between
    with database.session() as db:
        assert queue.claim(db, "w-1", utcnow()) is None
    assert (status_of(database, run_id).status, status_of(database, later).status) == ("canceled", "canceled")


def test_a_run_recovered_after_a_crash_lasted_until_its_last_sign_of_life(database, made):
    """Review of plan 14, M3: not the whole downtime of the server."""
    run_id = queued(database, made)
    with database.session() as db:
        started = utcnow() - timedelta(hours=8)
        run = db.get(Execution, run_id)
        run.status, run.started_at, run.worker_id = "running", started, "w-dead"
        run.lease_until = started + timedelta(seconds=30) + queue.LEASE  # renewed 30 s after its start
    with database.session() as db:
        assert queue.recover(db, utcnow()) == [run_id]
    assert status_of(database, run_id).duration_ms == 30_000
