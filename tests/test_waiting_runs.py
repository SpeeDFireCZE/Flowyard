# SPDX-License-Identifier: AGPL-3.0-or-later
"""A run that waits and its request never lose each other (audit of 24. 12. 2026): an answer that comes at the worst
moment, a request past its time, a run stopped after it was woken, a person asked who is deleted or whose number a new
account got."""
from __future__ import annotations

import time
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select, update
from sqlalchemy.orm import undefer

from flowyard import users_admin, workflows
from flowyard.models import Approval, Execution, User, Workflow, utcnow
from flowyard.runs import approvals, queue, records, service
from flowyard.secret_box import SecretBox
from tests._engine import definition, node
from tests._world import API, Beside, sign_in
from tests.test_approval_pages import _answer, _form_token, _request, _stored
from tests.test_approvals import _Asks, _approval, _asks, _waiting, settings  # noqa: F401 - fixtures
from tests.test_run_queue import made, pool, status_of, steps_of, wait_for  # noqa: F401 - fixtures
from tests.test_runs_hold_on import unheard  # noqa: F401 - a fixture


@pytest.mark.database
def test_an_answer_that_comes_while_the_reminder_wakes_the_run_is_not_lost(database, made, pool, monkeypatch):  # noqa: F811
    """The worker read why it was woken, then forgot why: an answer in between left the run waiting for ever."""
    run_id = _waiting(database, made, pool)
    request, answered, original = _approval(database, run_id), [], approvals.snapshot_of

    def meanwhile(approval, box):
        found = original(approval, box)
        if approval.wake_reason == "remind" and not answered:
            with database.session() as other:
                answered.append(approvals.answer(other, approval.id, answer="approved", by="link", comment=None,
                                                 now=utcnow()))
        return found

    monkeypatch.setattr(approvals, "snapshot_of", meanwhile)
    with database.session() as db:
        db.execute(update(Approval).where(Approval.id == request.id).values(remind_at=utcnow() - timedelta(seconds=1)))
    with database.session() as db:
        assert approvals.due(db, utcnow()) == [run_id]
    wait_for(database, run_id, "success")
    assert answered == [True] and status_of(database, run_id).status == "success"


@pytest.mark.database
def test_a_run_waits_and_goes_on_once_when_the_answer_of_a_commit_is_lost(database, made, pool, unheard):  # noqa: F811
    """Woken, it found no answer any more and began anew, every step before the approval done twice; and its request was
    opened twice, one nobody had the link of (review of the audit's changes)."""
    run_id = _waiting(database, made, pool)
    with database.session() as db:
        [request] = db.scalars(select(Approval).where(Approval.execution_id == run_id))
        assert approvals.by_token(db, _Asks.links[0].rsplit("/", 1)[1]) is request
        approvals.answer(db, request.id, answer="approved", by="Ann", comment=None, now=utcnow())
    wait_for(database, run_id, "success")
    assert [one.node_id for one in steps_of(database, run_id)] == ["m", "a", "s"] and len(_Asks.links) == 1


def _answered(db, request, _run_id):
    return approvals.answer(db, request, answer="approved", by="Ann", comment=None, now=utcnow())


def _expired(db, _request, _run_id):
    return approvals.due(db, utcnow() + timedelta(days=30))


def _paused(db, _request, run_id):
    approvals.store(db, run_id, {"node_id": "a", "produced": {}}, SecretBox(Fernet.generate_key().decode()))
    return queue.pause_owned(db, run_id, "w", now=utcnow())


@pytest.mark.database
@pytest.mark.parametrize("changed", [_answered, _expired, _paused])
def test_the_end_of_a_run_and_what_wakes_or_pauses_it_wait_in_one_order(world, changed):
    """Stop took the run, then its request, an answer the request, then the run: PostgreSQL ended one of the two, and Stop was
    a page 500 (review of the audit's changes)."""
    client, people, ids = world
    database = client.app.state.database
    run_id, _token = _request(client, people, ids)
    with database.session() as db:
        request = db.scalar(select(Approval.id).where(Approval.execution_id == run_id))
        db.execute(update(Approval).values(valid_until=utcnow() + timedelta(days=1)))
        if changed is _paused:
            db.execute(update(Execution).where(Execution.id == run_id).values(status="running", worker_id="w"))

    def change():
        with database.session() as db:
            return changed(db, request, run_id)

    other = Beside(change)
    with database.session() as db:
        db.execute(update(Execution).where(Execution.id == run_id).values(cancel_requested=True))  # as Stop begins
        other.start()
        time.sleep(0.5)
        if changed is _paused:  # its server lets go of it
            queue.interrupt(db, run_id, "w", utcnow())
        assert queue.cancel(db, run_id, utcnow()).status == "canceled"
    assert other.end() is None and not other.gave  # nothing to answer, to end or to pause any more


def test_a_request_past_its_time_takes_no_answer(world):
    """The scheduler ends it at its next tick; after a night of downtime it was still answered."""
    client, people, ids = world
    run_id, token = _request(client, people, ids)
    page = client.get(f"/approval/{token}")
    with client.app.state.database.session() as db:
        db.execute(update(Approval).values(valid_until=utcnow() - timedelta(hours=9)))
    late = client.post(f"/approval/{token}", data={"csrf_token": _form_token(page.text), "answer": "approved"})
    assert "This request expired." in late.text and "This request expired." in client.get(f"/approval/{token}").text
    assert _stored(client, run_id).answer is None
    with client.app.state.database.session() as db:
        stored = _stored(client, run_id)
        assert not approvals.answer(db, stored.id, answer="approved", by="link", comment=None, now=utcnow())
        assert approvals.due(db, utcnow()) == [run_id]


def _woken(client, people, ids):
    """A run its reminder put back in the queue, every worker busy."""
    run_id, token = _request(client, people, ids)
    with client.app.state.database.session() as db:
        db.execute(update(Approval).values(snapshot=b"what the run holds", remind_at=utcnow() - timedelta(seconds=1)))
        db.execute(update(Execution).where(Execution.id == run_id).values(started_at=utcnow(), worked_ms=1200))
        assert approvals.due(db, utcnow()) == [run_id]
    return run_id, token


@pytest.mark.parametrize("how", ["stop", "trash"])
def test_a_run_ended_in_the_queue_after_its_wake_closes_its_request(world, how):
    client, people, ids = world
    run_id, token = _woken(client, people, ids)
    with client.app.state.database.session() as db:
        if how == "stop":
            service.cancel(db, db.merge(people["mia"]), run_id)
        else:
            workflows.delete(db, db.merge(people["owner"]), ids["Invoices"])
            queue.claim(db, "w", utcnow())  # the queue ends the runs of a workflow in the trash
    with client.app.state.database.session() as db:
        request = db.scalar(select(Approval).options(undefer(Approval.snapshot)))
        run = db.get(Execution, run_id)
        assert (run.status, run.duration_ms) == ("canceled", 1200)
        assert request.state == "closed" and request.snapshot is None
    assert client.get(f"/approval/{token}").status_code == 404


def test_a_run_stopped_before_it_started_worked_no_time(world):
    client, people, ids = world
    with client.app.state.database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat", trigger_type="manualTrigger",
                             start_node_id="m", definition=definition([node("m", "manualTrigger", "Start")], []),
                             version_number=1, triggered_by=None)
        run.queued_at = utcnow() - timedelta(minutes=5)
        run_id = run.id
    with client.app.state.database.session() as db:
        ended = queue.cancel(db, run_id, utcnow())
        assert (ended.status, ended.duration_ms, ended.started_at) == ("canceled", 0, None)


def test_a_request_only_a_deleted_person_could_answer_ends_as_expired(world):
    """The run waited for nobody, for ever when the step has no Expires."""
    client, people, ids = world
    run_id, token = _request(client, people, ids, mode="signed_in", approvers=[f"user-{people['otto'].id}"])
    other_run, _other = _request(client, people, ids, mode="signed_in",
                                 approvers=[f"user-{people['otto'].id}", f"user-{people['mia'].id}"])
    with client.app.state.database.session() as db:
        db.execute(update(Approval).values(valid_until=None))
        users_admin.delete(db, db.get(User, people["owner"].id), people["otto"].id)
    assert (_stored(client, run_id).state, _stored(client, run_id).wake_reason) == ("expired", "expired")
    assert _stored(client, other_run).state == "open"  # Mia may still answer
    with client.app.state.database.session() as db:
        assert db.get(Execution, run_id).status == "queued" and db.get(Execution, other_run).status == "waiting"
    sign_in(client, people["mia"])
    assert client.get(f"/approval/{token}").status_code == 403


def test_a_comment_the_browser_lets_through_is_taken_and_a_refused_one_comes_back(world):
    client, people, ids = world
    run_id, token = _request(client, people, ids, comment_on=True)
    lines = "\r\n".join(["x" * 49] * 40)  # 1999 characters as the browser counts them, 2038 as it sends them
    refused = _answer(client, token, comment="y" * 2001)
    assert refused.status_code == 400 and "y" * 2001 in refused.text and _stored(client, run_id).state == "open"
    assert _answer(client, token, comment=lines + "\x00").status_code == 200
    assert _stored(client, run_id).comment == "\n".join(["x" * 49] * 40)


def test_the_editor_s_answer_goes_by_the_same_rule(world):
    client, people, ids = world
    run_id, _token = _request(client, people, ids, comment_on=True, editor=True)
    sign_in(client, people["mia"])
    sent = client.post(f"/api/v1/runs/{run_id}/approval", headers=API,
                       json={"answer": "approved", "comment": "\r\n".join(["x" * 49] * 40) + "\x00"})
    assert sent.status_code == 200 and _stored(client, run_id).comment == "\n".join(["x" * 49] * 40)
