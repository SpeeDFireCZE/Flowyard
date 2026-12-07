# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sums of insights (design of runs, B8; plan 14, Task 1): the end of a run adds it to the hour
of its start, in the same transaction; only production by a webhook, a schedule or On error counts
as production, the rest is one number of other runs; a run that never started, or whose end did not
happen, adds nothing."""
from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy
from alembic import command
from sqlalchemy import select

from flowyard import workflows
from flowyard.models import Execution, InsightsRollup, Workflow
from flowyard.runs import queue, records
from tests._world import add_user
from tests.test_migrations import _migrate
from tests.test_run_records import DEFINITION

STARTED = datetime(2026, 11, 29, 8, 20, tzinfo=UTC)


@pytest.fixture
def made(database):
    with database.session() as db:
        user = add_user(db, "Ivy", "member")
        return user, workflows.create(db, user, name="Counted").id


def running(database, workflow_id, *, environment="production", trigger="webhookTrigger", started=STARTED,
            worker="w-1"):
    with database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, workflow_id), environment=environment,
                             trigger_type=trigger, start_node_id="a", definition=DEFINITION, version_number=None,
                             triggered_by=None)
        run.status, run.started_at, run.worker_id = "running", started, worker
        return run.id


def end(database, run_id, status, *, seconds=2, worker="w-1"):
    with database.session() as db:
        started = db.get(Execution, run_id).started_at
        return queue.finish_owned(db, run_id, worker, status=status, now=started + timedelta(seconds=seconds))


def sums(database, workflow_id):
    with database.session() as db:
        return [(row.span, row.bucket_start, row.succeeded, row.failed, row.canceled, row.duration_ms, row.other_runs)
                for row in db.scalars(select(InsightsRollup).where(InsightsRollup.workflow_id == workflow_id)
                                      .order_by(InsightsRollup.bucket_start))]


HOUR = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)


def test_the_end_of_a_production_run_adds_it_to_the_hour_of_its_start(database, made):
    _user, workflow_id = made
    assert end(database, running(database, workflow_id), "success", seconds=2)
    assert end(database, running(database, workflow_id, trigger="scheduleTrigger"), "error", seconds=4)
    assert end(database, running(database, workflow_id, trigger="errorTrigger"), "canceled", seconds=9)
    assert sums(database, workflow_id) == [("hour", HOUR, 1, 1, 1, 6000, 0)]


def test_every_run_counts_in_its_environment_by_hand_too(database, made):
    """Plan 30, Task 1 (the owner, 3. 12.): Insights by environment, every run by how it ended."""
    _user, workflow_id = made
    end(database, running(database, workflow_id, environment="uat"), "success", seconds=1)
    end(database, running(database, workflow_id, environment="uat", trigger="manualTrigger"), "error", seconds=3)
    end(database, running(database, workflow_id, trigger="manualTrigger"), "error", seconds=5)  # by hand in production
    with database.session() as db:
        found = sorted((row.environment, row.succeeded, row.failed, row.duration_ms, row.other_runs)
                       for row in db.scalars(select(InsightsRollup).where(InsightsRollup.workflow_id == workflow_id)))
    assert found == [("production", 0, 1, 5000, 0), ("uat", 1, 1, 4000, 0)]


def test_a_run_that_never_started_or_whose_end_did_not_happen_adds_nothing(database, made):
    """Review Focus 2."""
    _user, workflow_id = made
    with database.session() as db:
        waiting = records.create(db, workflow=db.get(Workflow, workflow_id), environment="production",
                                 trigger_type="webhookTrigger", start_node_id="a", definition=DEFINITION,
                                 version_number=None, triggered_by=None).id
    with database.session() as db:
        queue.cancel(db, waiting, STARTED)  # canceled while queued: it never ran
    run_id = running(database, workflow_id)
    assert not end(database, run_id, "success", worker="w-other")  # no longer its own
    assert end(database, run_id, "success")
    assert not end(database, run_id, "error")  # ended already
    assert sums(database, workflow_id) == [("hour", HOUR, 1, 0, 0, 2000, 0)]


def test_two_runs_ending_at_once_in_one_hour_are_both_counted(database, made):
    """Review Focus 1: two workers (or two servers) at once."""
    _user, workflow_id = made
    first, second = (running(database, workflow_id, worker=worker) for worker in ("w-1", "w-2"))
    barrier = threading.Barrier(2)

    def one(run_id, worker):
        barrier.wait()
        end(database, run_id, "success", worker=worker)

    threads = [threading.Thread(target=one, args=pair) for pair in ((first, "w-1"), (second, "w-2"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert sums(database, workflow_id) == [("hour", HOUR, 2, 0, 0, 4000, 0)]


def test_the_sums_go_with_the_workflow_and_stay_when_its_runs_go(database, made):
    _user, workflow_id = made
    run_id = running(database, workflow_id)
    end(database, run_id, "success")
    with database.session() as db:
        db.delete(db.get(Execution, run_id))  # the upkeep of runs
    assert len(sums(database, workflow_id)) == 1
    with database.session() as db:
        db.delete(db.get(Workflow, workflow_id))  # deleted from the trash
    assert sums(database, workflow_id) == []


def test_0014_adds_the_sums_and_the_minutes_saved_and_going_back_takes_them_away(database_url):
    def shape():
        engine = sqlalchemy.create_engine(database_url)
        try:
            found = sqlalchemy.inspect(engine)
            return ("insights_rollups" in found.get_table_names(),
                    "time_saved_minutes" in {column["name"] for column in found.get_columns("workflows")})
        finally:
            engine.dispose()

    _migrate(database_url, command.upgrade, "0014")
    assert shape() == (True, True)
    _migrate(database_url, command.downgrade, "0013")
    assert shape() == (False, False)
    _migrate(database_url, command.upgrade, "0014")
    assert shape() == (True, True)
