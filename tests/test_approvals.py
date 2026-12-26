# SPDX-License-Identifier: AGPL-3.0-or-later
"""A run that waits for an answer (plan 35, Task 2; spec 2026-12-04-flowyard-approval-design.md, 2): the request,
its hashed token, pause and resume in the worker, wakes, cancel, the time it worked."""
from __future__ import annotations

import dataclasses
import hashlib
from datetime import timedelta
from typing import Any, ClassVar

import pytest
from sqlalchemy import select
from sqlalchemy.orm import undefer

from flowyard import nodes
from flowyard.engine import WaitForAnswer
from flowyard.models import Approval, Execution, utcnow
from flowyard.nodes.base import NodeType
from flowyard.runs import approvals, queue, upkeep, workers
from tests._engine import definition, edge, fields, node
from tests.test_run_queue import made, pool, queued, status_of, steps_of, wait_for  # noqa: F401 - fixtures
from tests.test_run_upkeep import make_run


class _Asks(NodeType):
    """A step for the tests: it opens a request (link mode), waits, and on an answer sends its items to yes."""
    type = "testAsks"
    label = "Asks"
    description = "Waits for an answer."
    group = "logic"
    outputs = ("yes", "no")
    params: ClassVar[list[dict[str, Any]]] = []
    links: ClassVar[list[str]] = []

    @staticmethod
    def run_batch(ctx):
        if ctx.wake is None or ctx.wake["reason"] == "remind":
            if ctx.wake is None:
                _Asks.links.append(ctx.run.request_approval({"node_id": ctx.node["id"], "mode": "link", "approvers": [], "comment_on": False,
                                                             "valid_for": None, "remind_after": None}))
            raise WaitForAnswer()
        return {"yes" if ctx.wake.get("answer") == "approved" else "no": list(ctx.items)}


FLOW = definition([node("m", "manualTrigger", "Start"), node("a", "testAsks", "Ask", None, 200),
                   node("s", "set", "After", fields(("x", "1")), 400)], [edge("m", "a"), edge("a", "s", "yes")])


@pytest.fixture(autouse=True)
def _asks(monkeypatch, settings):
    monkeypatch.setitem(nodes.REGISTRY, "testAsks", _Asks)
    _Asks.links.clear()


@pytest.fixture
def settings(settings):  # noqa: F811 - the request's link needs the address people use
    return dataclasses.replace(settings, public_origin="https://flow.example")


def _waiting(database, made, pool):  # noqa: F811
    run_id = queued(database, made, FLOW)
    pool()
    wait_for(database, run_id, "waiting")
    return run_id


def _approval(database, run_id):
    with database.session() as db:
        return db.scalar(select(Approval).options(undefer(Approval.snapshot)).where(Approval.execution_id == run_id))


def test_open_keeps_only_the_hash_of_the_token(database, made, pool):  # noqa: F811
    run_id = _waiting(database, made, pool)
    (link,) = _Asks.links
    token = link.rsplit("/", 1)[1]
    assert link == f"https://flow.example/approval/{token}"
    request = _approval(database, run_id)
    assert request.token_hash == hashlib.sha256(token.encode()).hexdigest() and token not in str(request.__dict__)
    with database.session() as db:
        assert approvals.by_token(db, token).id == request.id and approvals.by_token(db, "x" * 43) is None


def test_a_paused_run_waits_without_a_lease(database, made, pool):  # noqa: F811
    run_id = _waiting(database, made, pool)
    run = status_of(database, run_id)
    assert run.lease_until is None and run.worker_id is None and run.worked_ms is not None
    assert [step.node_id for step in steps_of(database, run_id)] == ["m"]
    assert _approval(database, run_id).snapshot is not None


def test_the_first_answer_wins(database, made, pool):  # noqa: F811
    run_id = _waiting(database, made, pool)
    request = _approval(database, run_id)
    with database.session() as db:
        assert approvals.answer(db, request.id, answer="rejected", by="Ann", comment=None, now=utcnow())
    with database.session() as db:
        assert not approvals.answer(db, request.id, answer="approved", by="Bob", comment="late", now=utcnow())
    request = _approval(database, run_id)
    assert (request.state, request.answer, request.answered_by, request.comment) == ("answered", "rejected", "Ann", None)
    run = wait_for(database, run_id, "success")
    assert [(step.node_id, step.status) for step in steps_of(database, run_id)] == [
        ("m", "success"), ("a", "success"), ("s", "skipped")]  # rejected: After got nothing
    assert run.status == "success"


def test_a_wake_resumes_a_run_once(database, made, pool):  # noqa: F811
    run_id = queued(database, made, FLOW)
    first = pool()
    wait_for(database, run_id, "waiting")
    first.stop(grace=5)  # a restart: the next server finds it in the database
    with database.session() as db:
        assert approvals.answer(db, _approval(database, run_id).id, answer="approved", by="link", comment=None,
                                now=utcnow())
    with database.session() as db:
        taken = [queue.claim(db, "one", utcnow()), queue.claim(db, "two", utcnow())]
    assert taken.count(run_id) == 1 and taken.count(None) == 1
    with database.session() as db:  # let a worker of the new server take it again
        db.get(Execution, run_id).status = "queued"
    pool()
    wait_for(database, run_id, "success")
    assert [step.node_id for step in steps_of(database, run_id)] == ["m", "a", "s"]


def test_a_run_whose_snapshot_is_gone_ends_in_words(database, made, pool):  # noqa: F811
    """forget-encryption-key takes what a waiting run resumes from: the run says so, it never starts anew."""
    run_id = _waiting(database, made, pool)
    with database.session() as db:
        db.query(Approval).update({"snapshot": None})
    with database.session() as db:
        assert approvals.answer(db, _approval(database, run_id).id, answer="approved", by="somebody", comment=None,
                                now=utcnow())
    wait_for(database, run_id, "error")
    with database.session() as db:
        assert db.get(Execution, run_id).error_message == workers.WAITED_IN_VAIN
    assert [step.node_id for step in steps_of(database, run_id)] == ["m"]


def test_due_expires_and_reminds_once(database, made):  # noqa: F811
    run_id = queued(database, made, FLOW)
    now = utcnow()
    with database.session() as db:
        db.get(Execution, run_id).status = "waiting"
        approvals.open(db, run_id, "a", mode="link", approvers=[], comment_on=False, valid_for=timedelta(hours=2),
                       remind_after=timedelta(hours=1), now=now)
    with database.session() as db:
        assert approvals.due(db, now + timedelta(minutes=30)) == []
    with database.session() as db:
        assert approvals.due(db, now + timedelta(minutes=61)) == [run_id]
    with database.session() as db:
        assert approvals.due(db, now + timedelta(minutes=62)) == []  # one wake, one reminder
        run = db.get(Execution, run_id)
        assert run.status == "queued" and _approval(database, run_id).wake_reason == "remind"
        run.status = "waiting"
        db.execute(Approval.__table__.update().values(wake_reason=None))
    with database.session() as db:
        assert approvals.due(db, now + timedelta(hours=3)) == [run_id]
    request = _approval(database, run_id)
    assert (request.state, request.wake_reason, request.reminded) == ("expired", "expired", True)


def test_the_runs_are_held_in_one_order(database, made, monkeypatch):  # noqa: F811
    """Two that hold them the other way round (a deleted account, the scheduler) waited for each other."""
    runs, now, held = [queued(database, made, FLOW) for _ in range(4)], utcnow(), []
    with database.session() as db:
        for number, run_id in reversed(list(enumerate(runs))):  # one ends, the next is reminded
            db.get(Execution, run_id).status = "waiting"
            approvals.open(db, run_id, "a", mode="people", approvers=["user-7", "user-8"], comment_on=False,
                           valid_for=timedelta(hours=1 if number % 2 else 9), remind_after=timedelta(hours=1), now=now)
    hold = approvals._hold
    monkeypatch.setattr(approvals, "_hold", lambda db, run_id: (held.append(run_id), hold(db, run_id)))
    with database.session() as db:
        approvals.forget(db, user_id=7)
    assert held == runs
    held.clear()
    with database.session() as db:
        assert approvals.due(db, now + timedelta(hours=2)) == runs
    assert held == runs


def test_cancel_ends_a_waiting_run_and_closes_its_request(database, made, pool):  # noqa: F811
    run_id = _waiting(database, made, pool)
    with database.session() as db:
        assert queue.cancel(db, run_id, utcnow()).status == "canceled"
    request = _approval(database, run_id)
    assert request.state == "closed" and request.snapshot is None
    with database.session() as db:
        assert not approvals.answer(db, request.id, answer="approved", by="link", comment=None, now=utcnow())


def test_the_duration_counts_working_time(database, made, pool):  # noqa: F811
    run_id = _waiting(database, made, pool)
    started = status_of(database, run_id).started_at
    with database.session() as db:  # an answer an hour later: the hour is no working time
        db.get(Execution, run_id).started_at = started - timedelta(hours=1)
    with database.session() as db:
        approvals.answer(db, _approval(database, run_id).id, answer="approved", by="link", comment=None, now=utcnow())
    run = wait_for(database, run_id, "success")
    assert run.started_at == started - timedelta(hours=1) and run.duration_ms < 60_000


def test_upkeep_never_deletes_a_waiting_run(database, made):  # noqa: F811
    _user, workflow_id = made
    waiting = make_run(database, workflow_id, status="waiting", age_days=90)
    upkeep.delete_old(database, utcnow())
    with database.session() as db:
        assert db.get(Execution, waiting) is not None


class _Leak(NodeType):
    """A step for the test: it puts its credential's token into its items (as an HTTP answer echoing it may)."""
    type = "testLeak"
    label = "Leak"
    description = "Gives its token."
    group = "action"
    credential_slots: ClassVar[list[dict[str, Any]]] = [{"name": "auth", "label": "Auth", "types": ["bearer"]}]
    params: ClassVar[list[dict[str, Any]]] = []

    @staticmethod
    def run_batch(ctx):
        return {"main": [{"json": {"token": ctx.credential("auth")["token"]}}]}


def test_a_resumed_run_still_masks_the_credentials_it_read_before_waiting(database, made, pool, settings,  # noqa: F811
                                                                          monkeypatch):
    """Review of plans 34-36, I1: the values read before the pause were unknown to the resumed walk's masking."""
    from flowyard.credentials import service
    from flowyard.secret_box import SecretBox

    monkeypatch.setitem(nodes.REGISTRY, "testLeak", _Leak)
    token = "tok-0123456789-secret-value"
    user, workflow_id = made
    with database.session() as db:
        from flowyard.models import Workflow

        credential = service.create(db, db.merge(user), SecretBox(settings.encryption_key),
                                    project_id=db.get(Workflow, workflow_id).project_id, name="Echo", type="bearer",
                                    production={"token": token}, production_hosts="example.com",
                                    uat_uses_production=True).id
    leak = node("l", "testLeak", "Leak", None, 100)
    leak["credentials"] = {"auth": credential}
    flow = definition([node("m", "manualTrigger", "Start"), leak, node("a", "testAsks", "Ask", None, 200),
                       node("s", "set", "After", fields(("x", "1")), 400)],
                      [edge("m", "l"), edge("l", "a"), edge("a", "s", "yes")])
    run_id = queued(database, made, flow)
    pool()
    wait_for(database, run_id, "waiting")
    with database.session() as db:
        approvals.answer(db, _approval(database, run_id).id, answer="approved", by="link", comment=None, now=utcnow())
    wait_for(database, run_id, "success")
    kept = [str(step.input) + str(step.outputs) for step in steps_of(database, run_id)]
    assert len(kept) == 4 and not any(token in one for one in kept)


class _Stopped(_Asks):
    """Asks, after somebody pressed Stop while it sent its request."""
    type = "testStopped"

    @staticmethod
    def run_batch(ctx):
        from flowyard.models import Execution as Run

        with ctx.run.database.session() as db:
            db.get(Run, ctx.run.execution_id).cancel_requested = True
        raise WaitForAnswer()


def test_stop_while_the_request_goes_out_ends_the_run(database, made, pool, monkeypatch):  # noqa: F811
    """Review of plans 34-36, minor: the run went on waiting instead of stopping."""
    monkeypatch.setitem(nodes.REGISTRY, "testStopped", _Stopped)
    monkeypatch.setattr(_Stopped, "type", "testStopped")
    import flowyard.engine.walk as walk_module

    monkeypatch.setattr(walk_module.RunContext, "database", database, raising=False)
    flow = definition([node("m", "manualTrigger", "Start"), node("a", "testStopped", "Ask", None, 200)],
                      [edge("m", "a")])
    run_id = queued(database, made, flow)
    pool()
    assert wait_for(database, run_id, "canceled", "waiting").status == "canceled"


def test_a_woken_run_of_a_trashed_workflow_closes_its_request(database, made):  # noqa: F811
    """Review of plans 34-36, minor: canceled at its claim, it kept its request open and its snapshot."""
    from flowyard.models import Workflow

    run_id = queued(database, made, FLOW)
    with database.session() as db:
        approvals.open(db, run_id, "a", mode="link", approvers=[], comment_on=False, valid_for=None,
                       remind_after=None, now=utcnow())
        db.get(Workflow, made[1]).deleted_at = utcnow()
    with database.session() as db:
        assert queue.claim(db, "one", utcnow()) is None
    assert _approval(database, run_id).state == "closed"
