# SPDX-License-Identifier: AGPL-3.0-or-later
"""A run whose step never looks whether it should stop (the owner, 30. 12. 2026: "so that one that got stuck could be turned off and did not hold
resources and the queue"; plan 97): it is ended without its thread, and another thread takes its place."""
from __future__ import annotations

import contextlib
import io
import itertools
import logging
import math
import threading
import time
from typing import ClassVar

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from flowyard import nodes, workflow_versions, workflows
from flowyard.engine import StepFailed, walk
from flowyard.models import Execution, ProjectVariable, RunFile, User, utcnow
from flowyard.nodes.base import NodeType
from flowyard.runs import queue, stuck, workers
from tests._engine import definition, edge, fields, node
from tests._speed import slower
from tests.test_run_queue import made, pool, queued, status_of, steps_of, wait_for  # noqa: F401 - fixtures


class Stuck(NodeType):
    """A step that hears nothing until the test lets it go."""
    type = "stuckStep"
    label = "Stuck"
    group = "action"
    params: ClassVar[list] = []
    entered: ClassVar[threading.Event] = threading.Event()
    go: ClassVar[threading.Event] = threading.Event()
    left: ClassVar[threading.Event] = threading.Event()
    then: ClassVar[list] = []  # what it does once the test let it go: called with its context; what that said is in `said`
    said: ClassVar[list] = []

    @classmethod
    def run_item(cls, ctx, index, item):
        Stuck.entered.set()
        Stuck.go.wait(30)
        for one in Stuck.then:
            try:
                Stuck.said.append(one(ctx))
            except StepFailed as failed:
                Stuck.said.append(failed.message)
        Stuck.left.set()
        return [item]


STUCK_FLOW = definition([node("m", "manualTrigger", "Start"), node("w", "stuckStep", "Hangs", x=200), node("s", "set", "Set", fields(("x", "1")), 400)],
                        [edge("m", "w"), edge("w", "s")])


@pytest.fixture
def hangs(monkeypatch):
    monkeypatch.setitem(nodes.REGISTRY, "stuckStep", Stuck)
    monkeypatch.setattr(stuck, "GIVE_UP", 0.4)
    monkeypatch.setattr(stuck, "LATE", 0.3)
    for event in (Stuck.entered, Stuck.go, Stuck.left):
        event.clear()
    Stuck.then, Stuck.said = [], []
    yield
    Stuck.go.set()


def _cancel(database, run_id):
    with database.session() as db:
        queue.cancel(db, run_id, utcnow())


def _answer(database, run_id):
    with database.session() as db:
        return db.scalar(select(Execution.response).where(Execution.id == run_id))


def _until(says, seconds=10):
    """Whether it comes to be so."""
    end = time.monotonic() + seconds * slower()
    while not (found := says()) and time.monotonic() < end:
        time.sleep(0.02)
    return found


def _recorded(database, run_id):
    return [step.node_name for step in steps_of(database, run_id)]


# Steps as _flow() takes them: (id, type, name, params, settings)
CALL = ("c", "runWorkflow", "Call", {}, {})
CALL_AND_GO_ON = ("c", "runWorkflow", "Call", {"send": "each"}, {"on_error": "continue"})  # also when the called run failed
HANGS = ("w", "stuckStep", "Hangs", {}, {})


def _flow(start, steps, called):
    """The start and the steps, each behind the one before it; what runs a workflow runs the one with the id `called`."""
    all_nodes = [start]
    for id, kind, name, params, more in steps:
        if kind == "runWorkflow":
            params = {**params, "workflow": called}
        all_nodes.append(node(id, kind, name, params, 200 * len(all_nodes), settings=more))
    return definition(all_nodes, [edge(one["id"], other["id"]) for one, other in itertools.pairwise(all_nodes)])


def _calling(database, made, first, *others):  # noqa: F811
    """The flow of the steps `first`: their call runs a workflow made of the next list of steps, the call in that one the next, and so on."""
    user, _workflow_id = made
    called = None
    for number, steps in reversed(list(enumerate(others, start=1))):  # the last one first: the one before it calls it
        flow = _flow(node("m", "calledByWorkflow", "When called", {"callers": "any"}), steps, called)
        with database.session() as db:
            owner = db.get(User, user.id)
            workflow = workflows.create(db, owner, name=f"Called {number}")
            workflow_versions.save(db, owner, workflow.id, target="uat", base_version=1, definition=flow)
            called = workflow.id
    return _flow(node("m", "manualTrigger", "Start"), first, called)


def _called_by(database, run_id):
    with database.session() as db:
        return db.scalar(select(Execution).where(Execution.parent_execution_id == run_id))


def _returns_as_it_is_let_go(running, monkeypatch):
    """The stuck step returns before the end of its run is written. Gives the thread it is in."""
    old, end = running.by_number[0], running.end

    def returns_meanwhile(execution_id, *given, **more):
        if threading.current_thread() is not old:  # the one that lets it go
            Stuck.go.set()
            old.join(10 * slower())
        return end(execution_id, *given, **more)

    monkeypatch.setattr(running, "end", returns_meanwhile)
    return old


def test_how_long_a_run_has_to_end():
    now, run = 1000.0, stuck.Running("server-0")
    assert not run.is_overdue(now, 5) and run.had is None  # nobody asked it, and it has no limit
    run.stop.set()
    looks = [run.is_overdue(now, 5) for _ in range(5)]
    assert looks == [False, False, False, False, True]  # the first one sees the stop, then 5, 10, 15 and 20 seconds
    late = stuck.Running("server-0", ends=now)
    assert [late.is_overdue(now + 1, 5) for _ in range(8)] == [False] * 7 + [True]  # 30 seconds are not enough
    ended = stuck.Running("server-0", ends=now + 1000, has_ended=True)
    ended.stop.set()
    assert not any(ended.is_overdue(now, 5) for _ in range(9)) and ended.is_overdue(now + 1001, 31) is False and ended.is_overdue(now + 1002, 31) is True
    assert stuck.Running("server-0").ends == math.inf


def test_a_stuck_run_is_ended_and_its_place_goes_to_the_next_one(database, made, pool, hangs, caplog):  # noqa: F811
    first, second = queued(database, made, STUCK_FLOW), queued(database, made)
    running = pool(1)
    assert Stuck.entered.wait(10)
    time.sleep(0.8)
    assert status_of(database, first).status == "running" and status_of(database, second).status == "queued"  # nobody asked it to stop
    with caplog.at_level(logging.WARNING, "flowyard.runs"):
        _cancel(database, first)
        ended = wait_for(database, first, "canceled", "error")
        assert (ended.status, ended.finished_at is not None, ended.lease_until) == ("canceled", True, None)
        assert wait_for(database, second, "success", "error").status == "success"
    assert running.behind.count() == 1 and any(str(first) in one.getMessage() for one in caplog.records)

    # what the stuck step does once it returns changes nothing, and its thread takes no other run
    before = _recorded(database, first)
    Stuck.go.set()
    assert Stuck.left.wait(10)
    assert _until(lambda: running.behind.count() == 0)
    assert status_of(database, first).status == "canceled" and _recorded(database, first) == before == ["Start"]
    third = queued(database, made)
    running.wake()
    assert wait_for(database, third, "success", "error").status == "success"
    assert sum(thread.is_alive() for thread in running.by_number.values()) == 1


def test_a_stuck_run_past_its_time_ends_by_itself_as_one_that_took_too_long(database, made, pool, hangs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(workers, "SECONDS_A_MINUTE", 0.05)
    first, second = queued(database, made, STUCK_FLOW), queued(database, made)
    pool(1)
    ended = wait_for(database, first, "canceled", "error")
    assert (ended.status, ended.error_message, ended.error_values, ended.error_node_id) == ("error", walk.TOO_LONG, {"minutes": 10}, "w")
    assert wait_for(database, second, "success", "error").status == "success"


def test_a_step_that_reacts_in_time_keeps_its_thread(database, made, pool, hangs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(stuck, "GIVE_UP", 60.0)
    first = queued(database, made, STUCK_FLOW)
    running = pool(1)
    thread = running.by_number[0]
    assert Stuck.entered.wait(10)
    held = running.running[first]
    _cancel(database, first)
    assert _until(lambda: held.had)  # a second look saw that it has to end
    Stuck.go.set()
    assert wait_for(database, first, "canceled", "error").status == "canceled"
    assert _until(lambda: first not in running.running)
    assert running.behind.count() == 0 and running.by_number[0] is thread and _recorded(database, first) == ["Start", "Hangs"]


def test_a_run_that_waits_for_a_stuck_one_it_called_ends_with_it(database, made, pool, hangs):  # noqa: F811
    first, second = queued(database, made, _calling(database, made, [CALL], [HANGS])), queued(database, made)
    running = pool(1)
    assert Stuck.entered.wait(10)
    _cancel(database, first)
    assert wait_for(database, first, "canceled", "error").status == "canceled"
    child = _called_by(database, first)
    assert wait_for(database, child.id, "canceled", "error").status == "canceled"
    assert wait_for(database, second, "success", "error").status == "success" and running.behind.count() == 1


def test_a_run_ended_with_the_one_it_called_does_not_go_on_when_the_step_returns(database, made, pool, hangs):  # noqa: F811
    """Only the called one was stopped; its caller was shown as ended, and sent its mail once the stuck step came back."""
    first = queued(database, made, _calling(database, made, [CALL_AND_GO_ON, ("t", "stuckStep", "Must not run", {}, {})], [HANGS]))
    running = pool(1)
    assert Stuck.entered.wait(10)
    Stuck.entered.clear()
    child = _called_by(database, first)
    _cancel(database, child.id)
    assert wait_for(database, child.id, "canceled", "error").status == "canceled"
    ended = wait_for(database, first, "canceled", "error")
    assert (ended.status, ended.error_message) == ("error", stuck.NOT_HEARD)
    Stuck.go.set()
    assert _until(lambda: running.behind.count() == 0) and not Stuck.entered.is_set() and _recorded(database, first) == ["Start"]


def test_what_a_stopped_run_called_is_stopped_with_it_however_deep(database, made, pool, hangs):  # noqa: F811
    first = queued(database, made, _calling(database, made, [CALL], [CALL], [HANGS]))
    pool(1)
    assert Stuck.entered.wait(10)
    second = _called_by(database, first)
    third = _called_by(database, second.id)
    _cancel(database, second.id)
    assert [wait_for(database, one, "canceled", "error").status for one in (first, second.id, third.id)] == ["error", "canceled", "canceled"]


def test_a_step_that_returns_as_its_run_is_let_go_leaves_one_thread_for_the_place(database, made, pool, hangs, monkeypatch):  # noqa: F811
    """The thread took the next run and was then counted as stuck: two of them for one place, with one name."""
    first, others = queued(database, made, STUCK_FLOW), [queued(database, made) for _ in range(3)]
    running = pool(1)
    assert Stuck.entered.wait(10)
    old = _returns_as_it_is_let_go(running, monkeypatch)
    _cancel(database, first)
    assert wait_for(database, first, "canceled", "error").status == "canceled"
    assert [wait_for(database, one, "success", "error").status for one in others] == ["success"] * 3
    assert not old.is_alive() and running.by_number[0].is_alive() and running.by_number[0] is not old
    assert sum(thread.name == "flowyard-worker-0" for thread in threading.enumerate()) == 1


def test_what_was_let_go_ends_as_that_says_it_whenever_its_step_returns(database, made, pool, hangs, monkeypatch):  # noqa: F811
    """Before the ends were written the step returned, and the run that called the stuck one was written as canceled: nobody had asked for that."""
    more = ("s", "set", "Set", fields(("x", "1")), {})
    first = queued(database, made, _calling(database, made, [CALL], [HANGS, more]))
    running = pool(1)
    assert Stuck.entered.wait(10)
    child = _called_by(database, first).id
    _returns_as_it_is_let_go(running, monkeypatch)
    _cancel(database, child)
    ended = wait_for(database, first, "canceled", "error", "success")
    assert (ended.status, ended.error_message) == ("error", stuck.NOT_HEARD) and status_of(database, child).status == "canceled"


def test_a_run_goes_on_when_the_one_it_called_ends_just_before_it_is_let_go(database, made, pool, hangs, monkeypatch):  # noqa: F811
    """Its step returned between the look at the runs and that: the run that called it was ended for nothing."""
    wait = ("s", "wait", "Wait", {"seconds": 1}, {})
    first = queued(database, made, _calling(database, made, [CALL_AND_GO_ON, wait], [HANGS, wait]))
    running = pool(1)
    thread = running.by_number[0]
    assert Stuck.entered.wait(10)
    child = _called_by(database, first).id
    asked, seen = queue.cancel_requested, []

    def returns_meanwhile(db, run_ids):
        found = asked(db, run_ids)
        seen.extend(found & {child})
        if len(seen) == 5 and not Stuck.go.is_set():
            Stuck.go.set()
            _until(lambda: child not in running.running)
            monkeypatch.setattr(stuck, "GIVE_UP", 0.0)  # at this look it would be let go
        return found

    monkeypatch.setattr(stuck, "GIVE_UP", 1000.0)
    monkeypatch.setattr(queue, "cancel_requested", returns_meanwhile)
    _cancel(database, child)
    ended = wait_for(database, first, "canceled", "error", "success")
    assert (ended.status, ended.error_message) == ("success", None) and status_of(database, child).status == "canceled"
    assert running.behind.count() == 0 and running.by_number[0] is thread


def test_a_run_that_waits_for_the_database_with_its_end_keeps_its_thread(database, made, pool, hangs, monkeypatch):  # noqa: F811
    """While the database was away its time to end went by, though its step had returned at once."""
    monkeypatch.setattr(stuck, "GIVE_UP", 1.0)
    monkeypatch.setattr(stuck, "MOST_A_LOOK", 0.1, raising=False)
    first = queued(database, made, STUCK_FLOW)
    running = pool(1)
    thread = running.by_number[0]
    assert Stuck.entered.wait(10)
    held = running.running[first]
    _cancel(database, first)
    assert held.stop.wait(10)
    session, back = database.session, time.monotonic() + 2.0

    @contextlib.contextmanager
    def away():
        if time.monotonic() < back:
            raise OperationalError("SELECT 1", None, Exception("connection refused"))
        with session() as db:
            yield db

    monkeypatch.setattr(database, "session", away)
    Stuck.go.set()
    time.sleep(max(0.0, back - time.monotonic()))
    assert wait_for(database, first, "canceled", "error", "success").status == "canceled"
    time.sleep(0.3)
    assert running.behind.count() == 0 and running.by_number[0] is thread


def test_a_run_whose_end_the_database_did_not_take_is_ended_by_its_lease(database, made, pool, hangs, monkeypatch, caplog):  # noqa: F811
    first, second = queued(database, made, STUCK_FLOW), queued(database, made)
    running = pool(1)
    assert Stuck.entered.wait(10)

    def away(*_given, **_more):
        raise OSError("the database is away")

    monkeypatch.setattr(stuck, "_end", away)
    _cancel(database, first)
    assert wait_for(database, second, "success", "error").status == "success"  # the place is free all the same
    assert status_of(database, first).status == "running" and any("their leases" in one.getMessage() for one in caplog.records)
    with database.session() as db:
        queue.recover(db, utcnow() + 2 * queue.LEASE, set(running.running))
    assert status_of(database, first).status == "canceled"


def test_a_pool_that_could_not_be_sized_then_is_sized_later(pool, monkeypatch):  # noqa: F811
    monkeypatch.setattr(workers, "FOLLOW_EVERY", 0.2)
    running = pool(1)
    sized = []

    def sizes(count):
        sized.append(count)
        if len(sized) == 1:
            raise OSError("the database is away")

    monkeypatch.setattr(running, "on_count", sizes)
    with pytest.raises(OSError):
        running.resize(2)
    assert _until(lambda: len(sized) == 2) and sized == [2, 2]


def test_a_place_is_given_on_without_asking_the_database_for_the_pool(database, made, pool, hangs, monkeypatch):  # noqa: F811
    """The others' leases waited for that, and the pool grew with every step that hung, past what an admin had saved."""
    first, second = queued(database, made, STUCK_FLOW), queued(database, made)
    running = pool(1)
    assert Stuck.entered.wait(10)
    sized = []
    monkeypatch.setattr(running, "on_count", sized.append)
    _cancel(database, first)
    assert wait_for(database, second, "success", "error").status == "success"
    running._follow()
    assert running.behind.count() == 1 and sized == []


def test_a_place_whose_thread_could_not_be_started_is_filled_later(database, made, pool, hangs, monkeypatch, caplog):  # noqa: F811
    """There was no room for another thread at that moment; the place stood empty until somebody saved Settings → Runs."""
    monkeypatch.setattr(workers, "FOLLOW_EVERY", 0.2)
    first, second = queued(database, made, STUCK_FLOW), queued(database, made)
    running = pool(1)
    assert Stuck.entered.wait(10)
    start, refused = threading.Thread.start, []

    def refuses(thread):
        if thread.name == "flowyard-worker-0" and not refused:
            refused.append(thread)
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuses)
    _cancel(database, first)
    assert wait_for(database, first, "canceled", "error").status == "canceled"
    assert wait_for(database, second, "success", "error").status == "success" and len(refused) == 1
    assert refused[0] not in running.threads and any("could not be started" in one.getMessage() for one in caplog.records)
    running.stop(grace=5)  # it joined the one that had never begun, and failed


def _starts_slowly(monkeypatch, name):
    """The thread of that name takes a while to start, as on a busy machine; the event says that it begins, the list has each start."""
    start, begins, starts = threading.Thread.start, threading.Event(), []

    def slowly(thread):
        if thread.name == name:
            starts.append(thread)
            begins.set()
            time.sleep(0.4)
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", slowly)
    return begins, starts


def test_a_server_that_stops_while_a_worker_starts_waits_for_it(database, made, pool, hangs, monkeypatch):  # noqa: F811
    """The stop found a thread that was not started yet, for which nobody can wait: it failed there, and the runs that went on were not ended as
    interrupted (GitHub's tests of 1.3.3, 31. 12. 2026)."""
    first = queued(database, made, STUCK_FLOW)
    running = pool(1)
    assert Stuck.entered.wait(10)
    begins, starts = _starts_slowly(monkeypatch, "flowyard-worker-1")
    more = threading.Thread(target=running.resize, args=(2,), name="more")
    more.start()
    assert begins.wait(5)
    running.stop(grace=0.1)
    more.join(5)
    assert status_of(database, first).status == "error" and _until(lambda: not starts[0].is_alive())


def test_two_that_fill_a_place_at_once_start_one_thread(database, made, pool, monkeypatch):  # noqa: F811
    running = pool(1)
    begins, starts = _starts_slowly(monkeypatch, "flowyard-worker-1")
    running.count = 2
    both = [threading.Thread(target=running.fill, name=f"fills {number}") for number in range(2)]
    for one in both:
        one.start()
    for one in both:
        one.join(5)
    assert begins.is_set() and len(starts) == 1 and starts[0] in running.threads


def test_so_many_threads_are_left_behind_and_no_more(database, made, pool, hangs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(stuck, "MOST_BEHIND", 1)
    runs = [queued(database, made, STUCK_FLOW) for _ in range(2)]
    last = queued(database, made)
    running = pool(1)
    for run_id in runs:  # both are ended
        assert Stuck.entered.wait(10)
        Stuck.entered.clear()
        _cancel(database, run_id)
        assert wait_for(database, run_id, "canceled", "error").status == "canceled"
    time.sleep(0.5)
    assert running.behind.count() == 1 and running.by_number[0].is_alive() and status_of(database, last).status == "queued"  # the second keeps its place
    Stuck.go.set()
    assert wait_for(database, last, "success", "error").status == "success"  # until its step returns


def test_what_the_threads_left_behind_are_at(database, made, pool, hangs):  # noqa: F811
    """For the notice to the admins (plan 98): the stuck step itself, of the run that was called, not the call."""
    first = queued(database, made, _calling(database, made, [CALL], [HANGS]))
    running = pool(1)
    assert Stuck.entered.wait(10) and running.behind.steps() == []
    child = _called_by(database, first)
    _cancel(database, first)
    assert _until(lambda: running.behind.count() == 1)
    assert running.behind.steps() == [stuck.Step(child.workflow_id, child.id, "Hangs")]
    Stuck.go.set()
    assert _until(lambda: running.behind.steps() == [])


def test_the_stop_of_the_server_waits_for_no_thread_left_behind(database, made, pool, hangs):  # noqa: F811
    first = queued(database, made, STUCK_FLOW)
    running = pool(1)
    assert Stuck.entered.wait(10)
    _cancel(database, first)
    assert _until(lambda: running.behind.count() == 1)
    begun = time.monotonic()
    running.stop(grace=120)
    assert time.monotonic() - begun < 10 * slower()


def test_a_run_let_go_as_too_long_starts_its_action_on_failure(database, made, pool, hangs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(workers, "SECONDS_A_MINUTE", 0.05)
    told = []
    monkeypatch.setattr(workers.failures, "start_failure_action", lambda db, execution, **_more: told.append(execution.id))
    late, asked = queued(database, made, STUCK_FLOW), queued(database, made, STUCK_FLOW)
    pool(1)
    assert wait_for(database, late, "canceled", "error").status == "error" and _until(lambda: told == [late])
    _cancel(database, asked)
    assert wait_for(database, asked, "canceled", "error").status == "canceled" and told == [late]


def test_a_run_that_tidies_up_for_long_behind_its_end_is_not_stuck(database, made, pool, hangs, monkeypatch):  # noqa: F811
    """Its files were deleted from a slow disk; a renewal did not find it any more, and the run that called it was ended with it."""
    monkeypatch.setattr(workers, "RENEW_EVERY", 0.05)
    Stuck.go.set()
    first = queued(database, made, _calling(database, made, [CALL], [("w", "stuckStep", "Works", {}, {})]))
    deletes, slow = workers.file_cleaning.after_a_run, []

    def slowly(database_, files, execution_id, now):
        if execution_id != first:
            slow.append(execution_id)
            time.sleep(1.5)
        return deletes(database_, files, execution_id, now)

    monkeypatch.setattr(workers.file_cleaning, "after_a_run", slowly)
    running = pool(1)
    thread = running.by_number[0]
    ended = wait_for(database, first, "canceled", "error", "success")
    assert (ended.status, ended.error_message) == ("success", None) and len(slow) == 1
    assert running.behind.count() == 0 and running.by_number[0] is thread


def test_a_step_whose_run_was_ended_without_it_keeps_nothing_there(database, made, pool, hangs):  # noqa: F811
    user, _workflow_id = made
    saves = [lambda ctx: ctx.run.save_file(io.BytesIO(b"late"), "late.txt", "text/plain"),
             lambda ctx: ctx.run.variables("write", {"name": "late", "value": 1, "type": "number"}),
             lambda ctx: ctx.run.request_approval({"node_id": "w", "mode": "anyone", "approvers": [], "comment_on": "never", "valid_for": 60, "remind_after": None}),
             lambda ctx: ctx.run.call_workflow(1, [{"json": {}}], False)]
    Stuck.then = saves
    first = queued(database, made, STUCK_FLOW)
    running = pool(1)
    assert Stuck.entered.wait(10)
    _cancel(database, first)
    assert wait_for(database, first, "canceled", "error").status == "canceled"
    Stuck.go.set()
    assert Stuck.left.wait(10) and Stuck.said == [stuck.NOT_HEARD] * len(saves)
    with database.session() as db:
        assert db.scalars(select(RunFile)).all() == [] == db.scalars(select(ProjectVariable)).all()
        assert db.scalars(select(Execution.id)).all() == [first]
    assert not [one for one in (running.files.root / str(first)).rglob("*") if one.is_file()]


def test_a_call_that_waits_for_its_answer_gets_none_of_a_step_that_returns_later(database, made, pool, hangs, caplog):  # noqa: F811
    hook = {"path": "late", "method": "POST", "respond": "after_last"}
    first = queued(database, made, definition([node("m", "webhookTrigger", "Hook", hook), node("w", "stuckStep", "Hangs", x=200)], [edge("m", "w")]))
    running = pool(1)
    assert Stuck.entered.wait(10)
    _cancel(database, first)
    assert wait_for(database, first, "canceled", "error").status == "canceled"
    Stuck.go.set()
    assert _until(lambda: running.behind.count() == 0) and _answer(database, first) is None
    assert not [one for one in caplog.records if "broke" in one.getMessage()]


def test_a_count_saved_meanwhile_stays(database, made, pool, hangs):  # noqa: F811
    queued(database, made, STUCK_FLOW)
    running = pool(1)
    assert Stuck.entered.wait(10)
    with running.resizing:  # an admin saves 3 at the moment the thread is left behind
        filling = threading.Thread(target=running.fill)
        filling.start()
        time.sleep(0.05)
        running._resize(3)
    filling.join(10)
    assert running.count == 3 and sorted(running.by_number) == [0, 1, 2]


def test_a_stuck_run_that_something_else_ended_gives_its_place_too(database, made, pool, hangs):  # noqa: F811
    """Maintenance ends what does not finish in time, and its thread went on to hold the place."""
    first = queued(database, made, STUCK_FLOW)
    running = pool(1)
    assert Stuck.entered.wait(10)
    running._interrupt_all()
    assert wait_for(database, first, "canceled", "error").error_message == queue.INTERRUPTED
    second = queued(database, made)
    assert wait_for(database, second, "success", "error").status == "success" and running.behind.count() == 1
    assert status_of(database, first).error_message == queue.INTERRUPTED


def test_in_a_package_a_run_is_at_the_step_in_it(database, made, pool, hangs):  # noqa: F811
    inside = [{**node(id, kind, name, None, x), "package": "p"} for id, kind, name, x in
              (("pi", "packageInput", "In", 0), ("w", "stuckStep", "Hangs", 200), ("po", "packageOutput", "Out", 400))]
    flow = definition([node("m", "manualTrigger", "Start"), node("c", "runPackage", "Call", {"package": "p"}, 200), *inside],
                      [edge("m", "c"), edge("pi", "w"), edge("w", "po")])
    flow["packages"] = [{"id": "p", "name": "Export", "folded": False}]
    first = queued(database, made, flow)
    running = pool(1)
    assert Stuck.entered.wait(10)
    assert stuck.at(running, first)[0] == "Hangs"


def test_a_run_that_another_server_ended_runs_no_other_step(database, made, pool, hangs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(workers, "RENEW_EVERY", 0.05)
    monkeypatch.setattr(stuck, "GIVE_UP", 60.0)
    steps = [node("m", "manualTrigger", "Start"), node("w", "stuckStep", "Hangs", x=200), node("t", "stuckStep", "Must not run", x=400)]
    first = queued(database, made, definition(steps, [edge("m", "w"), edge("w", "t")]))
    running = pool(1)
    assert Stuck.entered.wait(10)
    Stuck.entered.clear()
    with database.session() as db:
        run = db.get(Execution, first)
        run.status, run.worker_id, run.lease_until, run.finished_at = "error", None, None, utcnow()
    assert running.running[first].stop.wait(10)
    Stuck.go.set()
    assert _until(lambda: first not in running.running) and not Stuck.entered.is_set()


def test_where_a_run_is_at(database, made, pool, hangs):  # noqa: F811
    first = queued(database, made, STUCK_FLOW)
    running = pool(1)
    assert Stuck.entered.wait(10)
    name, seconds = stuck.at(running, first)
    assert name == "Hangs" and 0 <= seconds < 10 * slower() and stuck.at(running, first + 1000) is None
