# SPDX-License-Identifier: AGPL-3.0-or-later
"""The records of runs (design of runs, B1; plan 12, Task 1): a run with a copy of its
definition, its steps in order, its files, and the settings of how much of them is kept."""
from __future__ import annotations

from datetime import timedelta

import pytest
import sqlalchemy
from alembic import command
from sqlalchemy import func, select

from flowyard import instance_settings, workflows
from flowyard.models import Execution, ExecutionStep, RunFile, Workflow, utcnow
from flowyard.runs import queue, records
from tests._world import add_user
from tests.test_migrations import _migrate

DEFINITION = {"engine_version": 1, "nodes": [{"id": "a", "name": "Start", "type": "manualTrigger", "type_version": 1,
                                              "position": [0, 0], "params": {}, "credentials": {}, "settings": {}}],
              "edges": [], "settings": {}}


@pytest.fixture
def made(database):
    with database.session() as db:
        user = add_user(db, "Rita", "member")
        workflow = workflows.create(db, user, name="Reports")
        return user, workflow.id


def _run(database, user, workflow_id):
    with database.session() as db:
        execution = records.create(db, workflow=db.get(Workflow, workflow_id), environment="uat",
                                   trigger_type="manualTrigger", start_node_id="a", definition=DEFINITION,
                                   version_number=None, triggered_by=user.id)
        return execution.id


def test_a_run_is_queued_with_a_copy_of_its_definition(database, made):
    user, workflow_id = made
    run_id = _run(database, user, workflow_id)
    DEFINITION["nodes"][0]["name"] = "Changed later"
    try:
        with database.session() as db:
            run = db.get(Execution, run_id)
            assert (run.status, run.environment, run.trigger_type, run.version_number, run.triggered_by) == \
                ("queued", "uat", "manualTrigger", None, user.id)
            assert run.definition["nodes"][0]["name"] == "Start" and run.queued_at is not None
    finally:
        DEFINITION["nodes"][0]["name"] = "Start"


def test_steps_keep_their_order_and_finish_sets_the_duration(database, made):
    user, workflow_id = made
    run_id = _run(database, user, workflow_id)
    started = utcnow()
    with database.session() as db:
        run = db.get(Execution, run_id)
        run.started_at, run.status, run.worker_id = started, "running", "w"
        for position, name in ((1, "Second"), (0, "First")):
            records.add_step(db, run_id, {"position": position, "node_id": name.lower(), "node_name": name,
                                          "node_type": "set", "status": "success", "started_at": started,
                                          "finished_at": started, "duration_ms": 3, "input": [], "input_count": 0,
                                          "input_shown": 0, "outputs": {"main": [{"json": {"n": 1}}]},
                                          "output_counts": {"main": 1}, "outputs_shown": {"main": 1},
                                          "error": None})
        assert queue.finish_owned(db, run_id, "w", status="error", now=started + timedelta(milliseconds=1500),
                                  error_message="Too much data", error_values={"n": 2}, error_node_id="second")
    with database.session() as db:
        run = db.get(Execution, run_id)
        steps = db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run_id)
                           .order_by(ExecutionStep.position)).all()
        assert [step.node_name for step in steps] == ["First", "Second"]
        assert steps[0].outputs == {"main": [{"json": {"n": 1}}]}
        assert (run.status, run.duration_ms, run.error_message, run.error_values, run.error_node_id) == \
            ("error", 1500, "Too much data", {"n": 2}, "second")


def test_a_deleted_workflow_takes_its_runs_steps_and_files_along(database, made):
    user, workflow_id = made
    run_id = _run(database, user, workflow_id)
    with database.session() as db:
        records.add_step(db, run_id, {"position": 0, "node_id": "a", "node_name": "Start", "node_type": "manualTrigger",
                                      "status": "success", "started_at": utcnow(), "finished_at": utcnow(),
                                      "duration_ms": 0, "input": [], "input_count": 0, "input_shown": 0,
                                      "outputs": {}, "output_counts": {}, "outputs_shown": {}, "error": None})
        db.add(RunFile(id="f1", execution_id=run_id, name="a.png", mime="image/png", size=5 * 2**30, sha256="0" * 64))
    with database.session() as db:
        assert db.get(RunFile, "f1").size == 5 * 2**30  # BigInteger: more than 2 GB fits
        db.delete(db.get(Workflow, workflow_id))
    with database.session() as db:
        assert [db.scalar(select(func.count()).select_from(model)) for model in (Execution, ExecutionStep, RunFile)] \
            == [0, 0, 0]


@pytest.mark.parametrize(("getter", "key", "default", "low", "high", "unit"), [
    ("run_data_store_bytes", "runs.data_store_kb", 1024, 64, 16384, 1024),
    ("run_max_minutes", "runs.max_minutes", 10, 1, 120, 1),
    ("file_max_bytes", "runs.file_max_mb", 100, 1, 2048, 2**20),
    ("run_files_max_bytes", "runs.files_max_mb", 1024, 1, 20480, 2**20),
])
def test_the_settings_of_runs_have_their_defaults_and_ranges(database, getter, key, default, low, high, unit):
    read = getattr(instance_settings, getter)
    with database.session() as db:
        assert read(db) == default * unit
        for stored, expected in ((str(low - 1), low), (str(high + 1), high), ("abc", default), (str(low), low)):
            instance_settings.set(db, key, stored)
            assert read(db) == expected * unit


def test_0012_adds_the_tables_of_runs_and_going_back_drops_them(database_url):
    _migrate(database_url, command.upgrade, "0012")
    engine = sqlalchemy.create_engine(database_url)
    try:
        names = set(sqlalchemy.inspect(engine).get_table_names())
        assert {"executions", "execution_steps", "run_files"} <= names
    finally:
        engine.dispose()
    _migrate(database_url, command.downgrade, "0011")
    engine = sqlalchemy.create_engine(database_url)
    try:
        assert not {"executions", "execution_steps", "run_files"} & set(sqlalchemy.inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_the_hosts_http_request_may_call_are_lines_of_a_setting(database):
    with database.session() as db:
        assert instance_settings.http_allowed_hosts(db) == []
        instance_settings.set(db, "runs.http_allowed_hosts", " 10.0.0.5 \n\n*.corp.test:443\r\n")
        assert instance_settings.http_allowed_hosts(db) == ["10.0.0.5", "*.corp.test:443"]


def test_a_new_run_never_takes_the_id_of_one_deleted(database, made):
    """Review of plan 12, M8: SQLite gave the id of the newest run deleted to the next one, and with
    it the leftover folder of its files."""
    user, workflow_id = made
    first = _run(database, user, workflow_id)
    with database.session() as db:
        db.delete(db.get(Execution, first))
    assert _run(database, user, workflow_id) > first
