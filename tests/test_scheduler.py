# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step Schedule and the scheduler (design of runs, B3; plan 13, Task 3): the next slot every N
minutes or hours or at a time on chosen days in the instance's time zone, which environments run it,
one run for slots missed while the server was down, one claim of a slot by two schedulers."""
from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from flowyard import definitions, instance_settings, workflow_versions, workflows
from flowyard.models import Execution, ScheduleState, WorkflowVersion
from flowyard.runs import scheduler, service
from tests._engine import definition, edge, fields, node
from tests._world import add_user

PRAGUE = ZoneInfo("Europe/Prague")


def plan(**params):
    return definition([node("p", "scheduleTrigger", "Plan", {"mode": "every", "every": 10, "unit": "minutes", **params}),
                       node("s", "set", "Set", fields(("x", "1")), 200)], [edge("p", "s")])


@pytest.mark.parametrize(("params", "after", "expected"), [
    ({"mode": "every", "every": 10, "unit": "minutes"}, datetime(2026, 11, 29, 8, 3, tzinfo=UTC),
     datetime(2026, 11, 29, 8, 13, tzinfo=UTC)),
    ({"mode": "every", "every": 2, "unit": "hours"}, datetime(2026, 11, 29, 8, 3, tzinfo=UTC),
     datetime(2026, 11, 29, 10, 3, tzinfo=UTC)),
    # 08:00 in Prague is 07:00 UTC in winter and 06:00 UTC in summer (the change on 29 March 2026)
    ({"mode": "at", "at": "08:00", "days": "every_day"}, datetime(2026, 3, 28, 9, 0, tzinfo=UTC),
     datetime(2026, 3, 29, 6, 0, tzinfo=UTC)),
    ({"mode": "at", "at": "08:00", "days": "every_day"}, datetime(2026, 3, 28, 6, 0, tzinfo=UTC),
     datetime(2026, 3, 28, 7, 0, tzinfo=UTC)),
    # weekdays: Saturday 28 Nov after 08:00 -> Monday 30 Nov
    ({"mode": "at", "at": "08:00", "days": "weekdays"}, datetime(2026, 11, 28, 9, 0, tzinfo=UTC),
     datetime(2026, 11, 30, 7, 0, tzinfo=UTC)),
    ({"mode": "at", "at": "23:30", "days": "custom", "custom_days": "wed, fri"}, datetime(2026, 11, 26, 23, 0, tzinfo=UTC),
     datetime(2026, 11, 27, 22, 30, tzinfo=UTC)),
    # a cron (plan 63): Friday 11 Dec 18:59 in Prague -> Monday 14 Dec 07:00
    ({"mode": "cron", "cron": "* 7-18 * * 1-5"}, datetime(2026, 12, 11, 17, 59, tzinfo=UTC),
     datetime(2026, 12, 14, 6, 0, tzinfo=UTC)),
])
def test_the_next_slot(params, after, expected):
    assert scheduler.next_slot(params, after, PRAGUE) == expected


@pytest.mark.parametrize(("params", "field"), [
    ({"mode": "every", "every": 0, "unit": "minutes"}, "every"), ({"mode": "every", "every": 1441, "unit": "minutes"}, "every"),
    ({"mode": "every", "every": 169, "unit": "hours"}, "every"), ({"mode": "at", "at": "25:00"}, "at"),
    ({"mode": "at", "at": "8"}, "at"), ({"mode": "at", "at": "08:00", "days": "custom", "custom_days": "mon, funday"},
                                       "custom_days"),
    ({"mode": "cron", "cron": "60 * * * *"}, "cron"), ({"mode": "cron", "cron": "0 0 30 2 *"}, "cron"),
    ({"mode": "cron", "cron": ""}, "cron"),
])
def test_a_schedule_out_of_its_ranges_is_refused(params, field):
    errors, _warnings = definitions.check(plan(**params), full=True)
    assert [(problem.node_id, problem.field) for problem in errors] == [("p", field)]


def test_a_cron_problem_names_its_part():
    errors, _warnings = definitions.check(plan(mode="cron", cron="* 24 * * *"), full=True)
    assert [(problem.field, problem.message, problem.values) for problem in errors] == [
        ("cron", "{part_label}: {value} is not from {low} to {high}.", {"part_label": "Hour", "value": "24", "low": 0, "high": 23})]


def test_a_cron_that_reads_is_no_problem():
    errors, _warnings = definitions.check(plan(mode="cron", cron="* 7-18 * * 1-5"), full=True)
    assert errors == []


@pytest.fixture
def made(database):
    with database.session() as db:
        user = add_user(db, "Sam", "member")
        workflow = workflows.create(db, user, name="Planned")
        return user, workflow.id


def deploy(database, user, workflow_id, flow, *, production=True, uat=False):
    with database.session() as db:
        workflow_versions.save(db, user, workflow_id, target="production", base_version=1, definition=flow)
        workflow_versions.save(db, user, workflow_id, target="uat", base_version=2, definition=flow)
    with database.session() as db:
        workflows.switch(db, user, workflow_id, production=production, uat=uat)


def tick(database, now):
    with database.session() as db:
        return scheduler.tick(db, now)


def run_count(database, environment=None):
    with database.session() as db:
        query = select(func.count()).select_from(Execution)
        if environment:
            query = query.where(Execution.environment == environment)
        return db.scalar(query)


START = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)


def test_production_runs_on_its_slot_and_uat_only_when_asked(database, made):
    user, workflow_id = made
    deploy(database, user, workflow_id, plan(), uat=True)
    assert tick(database, START) == []  # the first slot is counted from now
    assert len(tick(database, START + timedelta(minutes=10))) == 1
    assert (run_count(database, "production"), run_count(database, "uat")) == (1, 0)
    with database.session() as db:  # Run in UAT too, at the step (plan 28b): a UAT version that says so
        workflow_versions.save(db, user, workflow_id, target="uat", base_version=2, definition=plan(uat_too=True))
    tick(database, START + timedelta(minutes=11))
    assert len(tick(database, START + timedelta(minutes=21))) == 2
    with database.session() as db:
        run = db.scalar(select(Execution).order_by(Execution.id.desc()).limit(1))
        assert run.trigger_type == "scheduleTrigger" and run.start_items[0]["json"]["scheduled_at"]
    with database.session() as db:
        workflows.switch(db, user, workflow_id, production=False, uat=False)
    assert tick(database, START + timedelta(hours=5)) == []


def test_slots_missed_while_down_give_one_run_and_the_next_counts_from_now(database, made):
    """Review Focus 2."""
    user, workflow_id = made
    deploy(database, user, workflow_id, plan())
    tick(database, START)
    assert len(tick(database, START + timedelta(minutes=35))) == 1  # three slots passed: one run
    with database.session() as db:
        state = db.scalar(select(ScheduleState))
        assert state.next_run_at == START + timedelta(minutes=45)


def test_two_schedulers_claim_one_slot_once(database, made):
    """Review Focus 2: two servers at once."""
    user, workflow_id = made
    deploy(database, user, workflow_id, plan())
    tick(database, START)
    barrier, found = threading.Barrier(2), []

    def one():
        barrier.wait()
        found.append(len(tick(database, START + timedelta(minutes=10))))

    threads = [threading.Thread(target=one) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert sorted(found) == [0, 1] and run_count(database) == 1


def test_a_run_by_hand_moves_nothing_and_a_change_counts_again(database, made):
    user, workflow_id = made
    deploy(database, user, workflow_id, plan(), uat=True)
    tick(database, START)
    with database.session() as db:
        before = db.scalar(select(ScheduleState.next_run_at))
        service.start_by_hand(db, user, workflow_id)
    with database.session() as db:
        assert db.scalar(select(ScheduleState.next_run_at)) == before
    with database.session() as db:
        workflow_versions.save(db, user, workflow_id, target="production", base_version=2, definition=plan(every=30))
    tick(database, START + timedelta(minutes=3))
    with database.session() as db:
        assert db.scalar(select(ScheduleState.next_run_at)) == START + timedelta(minutes=33)


def _saved(database, user, workflow_id, text, **schedule):
    """Another step of the workflow changed and saved to production; its schedule as it was."""
    flow = plan(**schedule)
    flow["nodes"][1]["params"] = fields(("x", text))
    with database.session() as db:
        newest = db.scalar(select(func.max(WorkflowVersion.number)).where(WorkflowVersion.workflow_id == workflow_id))
        workflow_versions.save(db, user, workflow_id, target="production", base_version=newest, definition=flow)


@pytest.mark.parametrize(("schedule", "looked", "saves", "looks", "runs"), [
    # saved as its slot came, before the scheduler looked: the day was lost
    ({"mode": "at", "at": "08:00"}, 7.99, [8.001], [8.002, 8.01, 20], 1),
    # the server was down over the slot, and the workflow saved right after its start
    ({"mode": "at", "at": "08:00"}, 7, [9.001], [9.002, 20], 1),
    # saved more often than its period: it never ran
    ({"mode": "every", "every": 6, "unit": "hours"}, 0, range(5, 120, 5), range(1, 121), 20),
])
def test_a_save_of_another_step_moves_no_slot(database, made, schedule, looked, saves, looks, runs):
    user, workflow_id = made
    midnight = datetime(2026, 11, 29, tzinfo=UTC)
    deploy(database, user, workflow_id, plan(**schedule))
    tick(database, midnight + timedelta(hours=looked))
    ran, saves = 0, list(saves)
    for hour in looks:
        while saves and saves[0] <= hour:
            _saved(database, user, workflow_id, str(saves.pop(0)), **schedule)
        ran += len(tick(database, midnight + timedelta(hours=hour)))
    assert ran == runs


def test_a_clock_that_was_ahead_stops_no_schedule(database, made):
    user, workflow_id = made
    deploy(database, user, workflow_id, plan())
    tick(database, START)
    assert len(tick(database, START + timedelta(hours=26))) == 1  # a day ahead for a moment, before the time was set
    ran = [len(tick(database, START + timedelta(minutes=minute))) for minute in range(1, 122, 10)]
    assert sum(ran) == 12  # nothing ran for 26 hours
    # another server, its clock two seconds behind, never runs a slot again that was taken by this one's
    deploy_daily = {"mode": "at", "at": "08:00"}
    _saved(database, user, workflow_id, "daily", **deploy_daily)
    tick(database, START - timedelta(hours=1))
    assert len(tick(database, START + timedelta(seconds=1))) == 1
    assert [tick(database, START - timedelta(seconds=1)), tick(database, START + timedelta(seconds=2))] == [[], []]


def test_a_schedule_counted_before_the_update_keeps_its_slot(database, made):
    """Migration 0056 empties the signatures: their form changed, and an update over 08:00 lost the day."""
    user, workflow_id = made
    deploy(database, user, workflow_id, plan())
    tick(database, START)
    with database.session() as db:
        db.scalar(select(ScheduleState)).signature = ""
    assert len(tick(database, START + timedelta(minutes=12))) == 1
    with database.session() as db:
        state = db.scalar(select(ScheduleState))
        assert state.signature and state.next_run_at == START + timedelta(minutes=20)


def test_the_time_zone_of_the_instance(database):
    with database.session() as db:
        assert instance_settings.time_zone(db) == ZoneInfo("UTC")
        admin = add_user(db, "Ada", "admin")
        instance_settings.set_time_zone(db, "Europe/Prague", actor=admin, ip=None)
        assert instance_settings.time_zone(db) == PRAGUE
        with pytest.raises(ValueError):
            instance_settings.set_time_zone(db, "Mars/Olympus", actor=admin, ip=None)
        instance_settings.set(db, "instance.time_zone", "Nowhere/At_All")
        assert instance_settings.time_zone(db) == ZoneInfo("UTC")  # a stored name no longer known


def test_a_broken_schedule_leaves_the_others_running_and_every_n_counts_from_its_slot(database, made):
    """Review of plan 13, M5: one schedule that fails (a stored value nobody checked) does not stop
    the tick of the others; and on time, every N counts from the slot, not from the tick."""
    from flowyard.models import Workflow

    user, workflow_id = made
    deploy(database, user, workflow_id, plan())
    with database.session() as db:
        other = workflows.create(db, user, name="Broken").id
    deploy(database, user, other, plan())
    with database.session() as db:  # its version as a hand in the database left it
        version = db.get(Workflow, other).production_version
        broken = {**version.definition, "nodes": [{**version.definition["nodes"][0],
                                                   "params": {"mode": "at", "at": "late"}}, *version.definition["nodes"][1:]]}
        version.definition = broken
    tick(database, START)
    assert len(tick(database, START + timedelta(minutes=10, seconds=4))) == 1
    with database.session() as db:
        state = db.scalar(select(ScheduleState).where(ScheduleState.workflow_id == workflow_id))
        assert state.next_run_at == START + timedelta(minutes=20)


def test_a_tick_reads_no_definition_of_a_workflow_that_is_switched_off(database, made):
    """Review of plan 13, M5: the versions of the workflows switched off are not loaded."""
    from sqlalchemy import event

    user, workflow_id = made
    deploy(database, user, workflow_id, plan(), production=False)
    seen = []
    listener = lambda *args: seen.append(args[2])  # noqa: E731 - the statement
    event.listen(database.engine, "before_cursor_execute", listener)
    try:
        tick(database, START)
    finally:
        event.remove(database.engine, "before_cursor_execute", listener)
    assert seen and not [statement for statement in seen if "definition" in statement]


@pytest.mark.empty_database  # it starts from a database with no schema
def test_0013_adds_what_the_triggers_need_and_going_back_takes_it_away(database_url):
    """Review of plan 13, M9: up to 0013, back to 0012 and up again, on both databases."""
    import sqlalchemy
    from alembic import command

    from tests.test_migrations import _migrate

    def shape():
        engine = sqlalchemy.create_engine(database_url)
        try:
            found = sqlalchemy.inspect(engine)
            return ({column["name"] for column in found.get_columns("workflows")} &
                    {"uat_schedule_enabled", "error_workflow_id", "error_workflow_set_by"},
                    "schedule_states" in found.get_table_names(),
                    {index["name"] for index in found.get_indexes("executions")} & {"ix_executions_error_of_execution_id"},
                    {key["name"] for key in found.get_foreign_keys("workflows")} &
                    {"fk_workflows_error_workflow_id_workflows", "fk_workflows_error_workflow_set_by_users"})
        finally:
            engine.dispose()

    full = ({"uat_schedule_enabled", "error_workflow_id", "error_workflow_set_by"}, True,
            {"ix_executions_error_of_execution_id"},
            {"fk_workflows_error_workflow_id_workflows", "fk_workflows_error_workflow_set_by_users"})
    _migrate(database_url, command.upgrade, "0013")
    assert shape() == full
    _migrate(database_url, command.downgrade, "0012")
    assert shape() == (set(), False, set(), set())
    _migrate(database_url, command.upgrade, "0013")
    assert shape() == full


def test_chosen_days_are_a_parameter_of_many_choices_kept_as_text():
    """The editor ticks the days (TODO, 3. 12.); the value stays the text "mon, wed" the scheduler and older
    versions read."""
    from flowyard import nodes

    param = next(one for one in nodes.REGISTRY["scheduleTrigger"].params if one["name"] == "custom_days")
    assert param["kind"] == "choices" and param["choices"] == list(nodes.steps.DAYS)
    assert definitions.check(plan(mode="at", at="08:00", days="custom", custom_days="mon, wed"), full=True) == ([], [])
    shown = next(one for one in nodes.describe() if one["type"] == "scheduleTrigger")
    labels = [choice["label"] for choice in next(p for p in shown["params"] if p["name"] == "custom_days")["choices"]]
    assert labels == ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
