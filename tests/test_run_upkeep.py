# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upkeep of old runs (design of runs, B9; plan 13, Task 6): finished runs older than the days
kept, or past the number kept a workflow, go in batches; a queued or running run never does."""
from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

import pytest
from sqlalchemy import select

from flowyard import instance_settings, workflows
from flowyard.models import Execution, Workflow, utcnow
from flowyard.runs import records, upkeep
from tests._world import add_user
from tests.test_run_records import DEFINITION


@pytest.fixture
def made(database):
    with database.session() as db:
        user = add_user(db, "Uma", "member")
        return user, workflows.create(db, user, name="Kept").id


def make_run(database, workflow_id, *, status="success", age_days=0):
    with database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, workflow_id), environment="uat", trigger_type="manualTrigger",
                             start_node_id="a", definition=DEFINITION, version_number=None, triggered_by=None)
        run.status = status
        run.queued_at = utcnow() - timedelta(days=age_days)
        return run.id


def kept(database):
    with database.session() as db:
        return set(db.scalars(select(Execution.id)))


def test_finished_runs_older_than_the_days_go_and_live_ones_stay(database, made):
    """Review Focus 5 of plan 13."""
    _user, workflow_id = made
    old = make_run(database, workflow_id, age_days=40)
    young = make_run(database, workflow_id, age_days=2)
    queued = make_run(database, workflow_id, status="queued", age_days=90)
    running = make_run(database, workflow_id, status="running", age_days=90)
    assert upkeep.delete_old(database, utcnow()) == 1
    assert kept(database) == {young, queued, running} and old not in kept(database)


def test_past_the_number_kept_the_oldest_finished_go(database, made, monkeypatch):
    _user, workflow_id = made
    monkeypatch.setattr(upkeep, "BATCH", 3)
    with database.session() as db:
        instance_settings.set(db, "runs.keep_per_workflow", "10")
    made_runs = [make_run(database, workflow_id, age_days=1) for _ in range(15)]
    assert upkeep.delete_old(database, utcnow()) == 5
    assert kept(database) == set(made_runs[5:])


def test_sqlite_is_vacuumed_at_night_after_a_delete_at_most_once(database, made, monkeypatch):
    """Review of plan 13, M6: in the night of the instance's time zone, only when the upkeep deleted
    something since the last one, at most once a night."""
    _user, workflow_id = made
    seen = []
    monkeypatch.setattr(upkeep, "_vacuum", lambda engine: seen.append(1))
    # the next night from now: the runs' ages are counted from now (a fixed night went off on 9. 12. 2026, when 40
    # days before then was exactly the 30 days kept)
    night = datetime.combine(datetime.now(UTC).date() + timedelta(days=1), time(2, 0), tzinfo=UTC)
    make_run(database, workflow_id, age_days=40)
    upkeep.tidy(database, None, night)
    make_run(database, workflow_id, age_days=40)
    upkeep.tidy(database, None, night + timedelta(hours=1))  # the same night
    make_run(database, workflow_id, age_days=40)
    upkeep.tidy(database, None, night + timedelta(hours=12))  # the afternoon: deleted, but no night
    upkeep.tidy(database, None, night + timedelta(days=1))  # the next night: due since the afternoon
    upkeep.tidy(database, None, night + timedelta(days=2))  # nothing deleted since
    assert len(seen) == (2 if database.engine.dialect.name == "sqlite" else 0)


def test_each_batch_of_the_upkeep_is_its_own_transaction(database, made, monkeypatch):
    """Review of plan 13, I4: the write lock is let go between the batches."""
    from sqlalchemy import event

    _user, workflow_id = made
    monkeypatch.setattr(upkeep, "BATCH", 3)
    for _ in range(7):
        make_run(database, workflow_id, age_days=40)
    commits = []
    listener = lambda connection: commits.append(1)  # noqa: E731
    event.listen(database.engine, "commit", listener)
    try:
        assert upkeep.delete_old(database, utcnow()) == 7
    finally:
        event.remove(database.engine, "commit", listener)
    assert len(commits) >= 3 and kept(database) == set()


def test_a_run_pointed_at_by_another_is_found_by_an_index(database):
    """Review of plan 13, I4: deleting a run looks for the runs of On error it started."""
    from sqlalchemy import inspect

    indexes = inspect(database.engine).get_indexes("executions")
    assert any(index["column_names"] == ["error_of_execution_id"] for index in indexes)


def test_a_failing_merge_of_insights_leaves_the_rest_of_the_round(database, made, monkeypatch):
    """Review of plan 14, M4."""
    from flowyard import insights

    _user, workflow_id = made
    make_run(database, workflow_id, age_days=40)

    def fails(database_, now):
        raise RuntimeError("busy")

    monkeypatch.setattr(insights, "merge_old", fails)
    swept = []
    files = type("Files", (), {"sweep": lambda self, db: swept.append(1)})()
    # at noon: a round at night vacuums SQLite at once, so the mark of a vacuum due would be gone
    upkeep.tidy(database, files, utcnow().replace(hour=12))
    assert kept(database) == set() and swept == [1]
    if database.engine.dialect.name == "sqlite":
        with database.session() as db:
            assert instance_settings.get(db, upkeep.VACUUM_DUE) == "1"
