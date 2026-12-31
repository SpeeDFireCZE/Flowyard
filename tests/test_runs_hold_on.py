# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a run lives through (audit of 24. 12. 2026): a database away for a moment, a clock that steps, a heartbeat whose
look failed, Stop and an answer in the moment the run changes its state; and what the log then holds."""
from __future__ import annotations

import contextlib
import logging
import threading
import time
from datetime import timedelta
from tests._speed import slower
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from flowyard import db as databases
from flowyard import nodes, workflow_versions, workflows
from flowyard.db import Database
from flowyard.engine import walk
from flowyard.files import DiskFileStore
from flowyard.models import Execution, ExecutionStep, Workflow, utcnow
from flowyard.runs import approvals, failures, queue, records, service, stuck, upkeep, workers
from flowyard.runs import start as starts
from tests._engine import definition, edge, fields, node
from tests.test_engine_pause import _Asks
from tests.test_calls import called, run_now
from tests.test_run_queue import SLOW_FLOW, Slow, made, pool, queued, slow, status_of, wait_for  # noqa: F401
from tests.test_run_to_a_step import start
from tests.test_webhook_auth import credential


def _refused():
    raise OperationalError("SELECT 1", None, Exception("connection refused"))


# --- a database that is away ----------------------------------------------------------------------------------------------

@pytest.mark.database
def test_a_run_goes_on_after_the_database_was_away_for_a_moment(database, made, pool, slow, monkeypatch):  # noqa: F811
    """Each record was tried once: PostgreSQL restarted, and every run that went on was over."""
    away, real = [False], database._sessions
    monkeypatch.setattr(database, "_sessions", lambda **more: _refused() if away[0] else real(**more))
    run_id = queued(database, made, SLOW_FLOW)
    pool().wake()
    assert Slow.entered.wait(10)
    away[0] = True
    Slow.go.set()  # the step's record, the next step's and the end meet a database that is away
    time.sleep(1.2)
    away[0] = False
    run = wait_for(database, run_id, "success", "error")
    assert (run.status, run.error_values) == ("success", None)


@pytest.mark.database
@pytest.mark.parametrize(("refused", "end"), [
    ([OperationalError("SELECT 1", None, Exception("connection refused"))] * 2, ("success", None)),
    ([OperationalError("SELECT value FROM project_variables", {}, Exception("disk full"))],
     ("error", {"detail": "OperationalError: disk full"}))])
@pytest.mark.parametrize(("kind", "params"), [
    ("crypto", {"operation": "hmac", "value": "x"}), ("set", fields(("region", "{{ vars.region }}"))),
    ("writeVariable", {"name": "seen", "value": "1", "type": "text"})])
def test_what_a_step_asks_of_the_database_is_asked_again(world, monkeypatch, kind, params, refused, end):
    """What a run writes was tried again, what its steps ask for was not: a second without the database ended the run, and
    its page showed the statement (review of the audit's changes)."""
    client, people, ids = world
    database, coming = client.app.state.database, []
    step = node("s", kind, "Step", params, 200)
    if kind == "crypto":
        step["credentials"] = {"secret": credential(client, people, ids, "secret", {"secret": "abcdef"})}
    flow = definition([node("m", "manualTrigger", "Start"), step], [edge("m", "s")])
    run_id = start(client, people["mia"], ids["Invoices"], flow)
    one = workers.Workers(database, client.app.state.settings, client.app.state.files, count=0)
    with database.session() as db:
        assert queue.claim(db, "w", utcnow()) == run_id
    real, attempt = database._sessions, walk._Walk.attempt

    def begun(self, work, settings, index, node_id, *more):
        coming.extend(refused if node_id == "s" else [])
        return attempt(self, work, settings, index, node_id, *more)

    def sessions(**more):
        if coming:
            raise coming.pop()
        return real(**more)

    monkeypatch.setattr(walk._Walk, "attempt", begun)
    monkeypatch.setattr(database, "_sessions", sessions)
    one._execute(run_id, "w")
    with database.session() as db:
        run = db.get(Execution, run_id)
        assert (run.status, run.error_values) == end


@pytest.fixture
def unheard(monkeypatch):
    """The first commit of everything a run insists on is done, but the connection is lost before its answer."""
    this, insist, session = threading.local(), Database.insist, Database.session

    def insisted(self, work, **more):
        this.loses = True
        try:
            return insist(self, work, **more)
        finally:
            this.loses = False

    @contextlib.contextmanager
    def lost(self):
        with session(self) as db:
            yield db
        if getattr(this, "loses", False):
            this.loses = False
            raise OperationalError("COMMIT", None, Exception("connection refused"))

    monkeypatch.setattr(Database, "insist", insisted)
    monkeypatch.setattr(Database, "session", lost)


@pytest.mark.database
def test_nothing_is_done_twice_when_the_answer_of_a_commit_is_lost(world, unheard):
    """Asked again a workflow was called twice, a step had two records and a file could not be kept; an action on failure ran
    twice (review of the audit's changes)."""
    client, people, ids = world
    target = called(client, people, ids, "Called", [node("c", "calledByWorkflow", "Called", {"callers": "project"}),
                                                    node("s", "noOp", "Nothing", None, 200)], [edge("c", "s")])
    call = {"workflow": target, "send": "all"}
    flow = definition([node("m", "manualTrigger", "Start"), node("f", "toFile", "File", {"format": "csv"}, 200),
                       node("w", "runWorkflow", "Wait", {**call, "wait": True}, 400), node("q", "runWorkflow", "Go", {**call, "wait": False}, 600)],
                      [edge("m", "f"), edge("f", "w"), edge("w", "q")])
    run_id = start(client, people["mia"], ids["Invoices"], flow)
    status, steps = run_now(client, run_id)
    assert status == "success" and set(steps) == {"m", "f", "w", "q"}
    with client.app.state.database.session() as db:
        assert db.scalar(select(func.count()).where(ExecutionStep.execution_id == run_id)) == 4
        assert sorted(db.scalars(select(Execution.status).where(Execution.parent_execution_id == run_id))) == ["queued", "success"]


@pytest.mark.database
def test_an_action_on_failure_starts_once_when_the_answer_of_a_commit_is_lost(world, unheard):
    client, people, ids = world
    failing = {**node("b", "code", "Breaks", {"mode": "all", "code": "throw new Error('no')"}, 200)}
    handler = node("e", "errorTrigger", "When it fails", {}, 0, 300)
    start_step = {**node("m", "scheduleTrigger", "Start", {"rules": [{"every": "day", "at": "03:00"}]}),
                  "settings": {"on_failure": {"run": "step", "node": "e"}}}
    flow = definition([start_step, failing, handler], [edge("m", "b")])
    database = client.app.state.database
    with database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="production", trigger_type="scheduleTrigger",
                             start_node_id="m", definition=flow, version_number=1, triggered_by=None)
        run.status, run_id = "error", run.id
    workers.Workers(database, client.app.state.settings, client.app.state.files, count=0)._after_error(run_id)
    with database.session() as db:
        assert db.scalar(select(func.count()).where(Execution.error_of_execution_id == run_id)) == 1


def test_only_a_database_that_comes_back_is_tried_again(database):
    tries = []

    def broken(db):
        tries.append(1)
        db.execute(text("SELECT nothing FROM nowhere"))

    with pytest.raises(Exception, match="nowhere"):
        database.insist(broken, seconds=5)
    assert len(tries) == 1
    began = time.monotonic()
    with pytest.raises(OperationalError):
        Database("postgresql://nobody@127.0.0.1:9/none").insist(lambda db: db.execute(text("SELECT 1")), seconds=1)
    assert 0.9 < time.monotonic() - began < 6 * slower()


def test_a_run_that_broke_says_why_without_the_statement(world, monkeypatch):
    client, people, ids = world
    run_id = start(client, people["mia"], ids["Invoices"], definition([node("m", "manualTrigger", "Start")], []))
    one = workers.Workers(client.app.state.database, client.app.state.settings, client.app.state.files, count=0)
    with client.app.state.database.session() as db:
        assert queue.claim(db, "w", utcnow()) == run_id

    def full(*_given, **_more):
        raise OperationalError("INSERT INTO execution_steps (input) VALUES ('Mia''s data')", {}, Exception("disk full"))

    monkeypatch.setattr(one, "_walk", full)
    one._execute(run_id, "w")
    with client.app.state.database.session() as db:
        assert db.get(Execution, run_id).error_values == {"detail": "OperationalError: disk full"}


def test_a_database_that_is_away_is_said_once_a_minute(database, settings, tmp_path, caplog, monkeypatch):
    """Twelve kilobytes a look, twenty looks in five seconds: the log's older files, and the cause in them, were gone."""
    one = workers.Workers(database, settings, DiskFileStore(tmp_path / "files"), count=8, poll=0.05)
    one.start()
    real = database._sessions
    with caplog.at_level(logging.WARNING, logger="flowyard"):
        monkeypatch.setattr(database, "_sessions", lambda **_more: _refused())
        time.sleep(1)
        monkeypatch.setattr(database, "_sessions", real)
        time.sleep(0.5)
        one.stop(grace=3)
    said = [record for record in caplog.records if record.name.startswith("flowyard")]
    assert [record.getMessage() for record in said][0] == "The database cannot be used now: connection refused"
    assert len(said) == 2 and "can be used again" in said[1].getMessage() and not any(record.exc_info for record in said)


def test_what_was_asked_before_the_database_went_away_does_not_say_that_it_is_back(caplog, monkeypatch):
    """A worker whose look had begun ended well a moment after another one's failed: gone, back after 0 s, gone."""
    away, now = databases.Away(), [100.0]
    monkeypatch.setattr(databases, "time", SimpleNamespace(monotonic=lambda: now[0]))
    with caplog.at_level(logging.WARNING, logger="flowyard"):
        for _look in range(2):
            with pytest.raises(OperationalError) as refused:
                _refused()
            assert away.tells(refused.value)
            away.works()
        now[0] += 3
        away.works()
        away.works()
    assert [record.getMessage() for record in caplog.records] == [
        "The database cannot be used now: connection refused", "The database can be used again, after 3 s"]


def test_the_tasks_say_it_once_too(database, settings, caplog, monkeypatch):
    """A trace for each of them, every minute."""
    from flowyard import tasks

    monkeypatch.setattr(database, "_sessions", lambda **_more: _refused())
    with caplog.at_level(logging.WARNING, logger="flowyard"):
        tasks.TaskRunner(database, settings)._round(utcnow())
    [said] = caplog.records
    assert said.getMessage() == "The database cannot be used now: connection refused" and not said.exc_info


@pytest.mark.parametrize(("running", "hour", "expected"), [(False, 2, 1), (True, 2, 0), (True, 4, 1)])
def test_a_vacuum_waits_for_the_runs_until_the_last_hour_of_the_night(database, made, monkeypatch, running, hour, expected):  # noqa: F811
    from flowyard import instance_settings

    if database.backend != "sqlite":
        pytest.skip("SQLite only")
    run_id = queued(database, made)
    now = utcnow().replace(hour=hour)
    with database.session() as db:
        if running:
            queue.claim(db, "w", utcnow())
        else:
            queue.cancel(db, run_id, utcnow())
        instance_settings.set(db, upkeep.VACUUM_DUE, "1")
    seen = []
    monkeypatch.setattr(upkeep, "_vacuum", lambda engine: seen.append(1))
    upkeep.tidy(database, None, now)
    assert len(seen) == expected


def test_a_vacuum_that_failed_is_still_due(database, made, monkeypatch):  # noqa: F811
    from flowyard import instance_settings

    if database.backend != "sqlite":
        pytest.skip("SQLite only")
    with database.session() as db:
        instance_settings.set(db, upkeep.VACUUM_DUE, "1")
    monkeypatch.setattr(upkeep, "_vacuum", lambda engine: _refused())
    assert upkeep.tidy(database, None, utcnow().replace(hour=2))[1] == ["runs"]
    with database.session() as db:
        assert instance_settings.get(db, upkeep.VACUUM_DUE) == "1"


# --- the heartbeat, clocks, and a run that changes its state ----------------------------------------------------------------

def test_the_heartbeat_outlives_a_look_that_failed(database, made, pool, slow, monkeypatch):  # noqa: F811
    monkeypatch.setattr(workers, "FOLLOW_EVERY", 0.1)
    one = pool()
    run_id = queued(database, made, SLOW_FLOW)
    one.wake()
    assert Slow.entered.wait(10)
    one.on_count, one.pool_count = (lambda count: (_ for _ in ()).throw(RuntimeError("can't start new thread"))), 99
    time.sleep(0.5)
    with database.session() as db:
        queue.cancel(db, run_id, utcnow())
    end = time.monotonic() + 5
    while not one.running[run_id].stop.is_set() and time.monotonic() < end:
        time.sleep(0.02)
    assert one.heartbeat.is_alive() and one.running[run_id].stop.is_set()
    Slow.go.set()


def test_a_clock_that_steps_forward_ends_no_run_of_this_server(database, made, pool, slow, monkeypatch):  # noqa: F811
    shift = [timedelta(0)]
    monkeypatch.setattr(workers, "clock", lambda _db: utcnow() + shift[0])
    monkeypatch.setattr(workers, "RECOVER_EVERY", 0.1)
    run_id = queued(database, made, SLOW_FLOW)
    pool().wake()
    assert Slow.entered.wait(10)
    shift[0] = timedelta(seconds=75)  # a virtual machine resumed; before the next renewal of the lease
    time.sleep(0.6)
    assert status_of(database, run_id).status == "running"
    Slow.go.set()


@pytest.mark.database
def test_a_lease_goes_by_the_clock_all_servers_share(database, made, pool, slow, monkeypatch):  # noqa: F811
    """A server whose clock is a day behind took a run with a lease long gone: the next server ended it at once."""
    if database.backend != "postgresql":
        pytest.skip("SQLite's servers are one machine")
    monkeypatch.setattr(workers, "utcnow", lambda: utcnow() - timedelta(days=1))
    run_id = queued(database, made, SLOW_FLOW)
    pool().wake()
    assert Slow.entered.wait(10)
    with database.session() as db:
        assert queue.recover(db, utcnow()) == []
    Slow.go.set()
    wait_for(database, run_id, "success")


@pytest.mark.database
def test_stop_holds_a_run_that_pauses_meanwhile(database, made, monkeypatch):  # noqa: F811
    """It paused between "queued or waiting?" and "running?": Stop stopped nothing, and said it did."""
    run_id = queued(database, made, SLOW_FLOW)
    with database.session() as db:
        assert queue.claim(db, "w", utcnow()) == run_id
    real, paused = queue._end, []

    def pause():
        with database.session() as other:
            paused.append(queue.pause_owned(other, run_id, "w", now=utcnow()))

    def paused_right_after(*given, **more):
        ended = real(*given, **more)
        thread = threading.Thread(target=pause, daemon=True)
        thread.start()
        thread.join(0.3)  # it waits for the row that Stop holds
        return ended

    monkeypatch.setattr(queue, "_end", paused_right_after)
    with database.session() as db:
        assert queue.cancel(db, run_id, utcnow()).cancel_requested
    end = time.monotonic() + 5
    while not paused and time.monotonic() < end:
        time.sleep(0.02)
    assert paused == [False] and status_of(database, run_id).status == "running"  # its worker ends it as stopped


def test_a_run_asked_to_stop_ends_as_stopped_when_its_server_goes(database, made):  # noqa: F811
    """It ended as an error, and its action on failure started."""
    ids = [queued(database, made, SLOW_FLOW) for _ in range(2)]
    with database.session() as db:
        for run_id in ids:
            assert queue.claim(db, "w", utcnow()) == run_id
            assert queue.cancel(db, run_id, utcnow()).cancel_requested
        assert queue.interrupt(db, ids[0], "w", utcnow())
        assert queue.recover(db, utcnow() + timedelta(minutes=5)) == [ids[1]]
    assert [status_of(database, run_id).status for run_id in ids] == ["canceled", "canceled"]


def test_a_run_taken_again_as_its_worker_lets_go_of_it_stays_known(world, monkeypatch):
    """Answered in the moment it paused, and taken by another worker of the server: its lease was renewed by nobody."""
    monkeypatch.setitem(nodes.REGISTRY, "testAsks", _Asks)
    client, people, ids = world
    database = client.app.state.database
    flow = definition([node("m", "manualTrigger", "Start"), node("a", "testAsks", "Ask", None, 200)], [edge("m", "a")])
    run_id = start(client, people["mia"], ids["Invoices"], flow)
    one = workers.Workers(database, client.app.state.settings, client.app.state.files, count=0)
    with database.session() as db:
        assert queue.claim(db, "one", utcnow()) == run_id
        approvals.open(db, run_id, "a", mode="link", approvers=[], comment_on=False, valid_for=None, remind_after=None,
                       now=utcnow())
    real, other = queue.pause_owned, stuck.Running("two", threading.Event())

    def answered_at_once(db, *given, **more):
        paused = real(db, *given, **more)
        one.running[run_id] = other  # as the _execute of the worker that takes it does first
        return paused

    monkeypatch.setattr(queue, "pause_owned", answered_at_once)
    one._execute(run_id, "one")
    assert one.running == {run_id: other}


# --- actions on failure ------------------------------------------------------------------------------------------------------

def test_a_handler_whose_call_fails_into_the_handler_ends(world):
    """On error calls "Tell the team", whose own failure starts On error: some seventy runs a second, for ever."""
    client, people, ids = world
    database, mia = client.app.state.database, people["mia"]
    with database.session() as db:
        errors, tell = (workflows.create(db, mia, name=name, project_id=ids["finance"]).id for name in ("Errors", "Tell"))
    failing = {"on_failure": {"run": "workflow", "workflow": errors}}
    stop = node("x", "stopAndError", "Send", {"message": "the chat does not answer"}, 200)
    for workflow_id, flow in (
            (errors, definition([node("e", "errorTrigger", "On error"),
                                 node("r", "runWorkflow", "Tell", {"workflow": tell, "send": "all", "wait": True}, 200)],
                                [edge("e", "r")])),
            (tell, definition([node("c", "calledByWorkflow", "Called", {"callers": "project"}, settings=failing), stop],
                              [edge("c", "x")])),
            (ids["Invoices"], definition([node("m", "manualTrigger", "Start", settings=failing), stop], [edge("m", "x")]))):
        with database.session() as db:
            workflow_versions.save(db, mia, workflow_id, target="production", base_version=1, definition=flow)
    with database.session() as db:
        workflows.get_visible(db, mia, ids["Invoices"]).production_active = True
    with database.session() as db:
        service.start_by_hand(db, mia, ids["Invoices"], environment="production")
    one = workers.Workers(database, client.app.state.settings, client.app.state.files, count=2, poll=0.05)
    one.start()
    try:
        counts = []
        while len(counts) < 60 and (len(counts) < 10 or counts[-1] != counts[-8]):
            time.sleep(0.1)
            with database.session() as db:
                counts.append(db.scalar(select(func.count()).select_from(Execution)))
    finally:
        one.stop(grace=5)
    assert counts[-1] == 6  # Invoices, On error, Tell, On error, Tell, On error: the last one may call nothing more


def test_an_action_on_failure_a_full_queue_refuses_is_said(world, monkeypatch, caplog):
    client, people, ids = world
    database = client.app.state.database
    with database.session() as db:
        errors = workflows.create(db, people["mia"], name="Errors", project_id=ids["finance"]).id
    with database.session() as db:
        workflow_versions.save(db, people["mia"], errors, target="production", base_version=1,
                               definition=definition([node("e", "errorTrigger", "On error")], []))
    action = {"on_failure": {"run": "workflow", "workflow": errors, "set_by": people["mia"].id}}
    monkeypatch.setattr(starts, "MAX_QUEUED", 0)
    with caplog.at_level(logging.WARNING), database.session() as db:
        failed = Execution(workflow_id=ids["Invoices"], environment="production", trigger_type="manualTrigger",
                           start_node_id="m", definition=definition([node("m", "manualTrigger", "Start", settings=action)], []),
                           start_items=[], status="error")
        db.add(failed)
        db.flush()
        assert failures.start_failure_action(db, failed, public_origin=None) is None
        assert f"run {failed.id}: its action on failure did not start: " in caplog.text


def test_queueing_a_run_reads_the_queued_ones_only(database, made):  # noqa: F811
    """SQLite took the index by workflow and read every finished run, the write lock held: 230 ms with 1000 runs of 1 MB."""
    if database.backend != "sqlite":
        pytest.skip("PostgreSQL chooses by its statistics")
    from sqlalchemy import event

    seen = []
    event.listen(database.engine, "before_cursor_execute", lambda *given: seen.append((given[2], given[3])))
    with database.session() as db:
        from flowyard.models import Workflow

        starts.queue_run(db, db.get(Workflow, made[1]), environment="uat", start_node=SLOW_FLOW["nodes"][0],
                         definition=SLOW_FLOW, version_number=None, items=[])
        asked = next(one for one in seen if "count(*)" in one[0] and "executions" in one[0])
        plan = " ".join(row[-1] for row in db.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + asked[0], asked[1]))
    assert "ix_executions_status" in plan
