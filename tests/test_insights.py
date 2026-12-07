# SPDX-License-Identifier: AGPL-3.0-or-later
"""The numbers of insights (design of runs, B8; plan 14, Task 2): the sums of the workflows one may
see for a period, by hours up to 48 hours and by days of the instance's time zone beyond; old hours
merged into days without changing a sum."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from flowyard import insights
from flowyard.models import InsightsRollup, Workflow
from tests._world import build, set_role

NOW = datetime(2026, 11, 29, 10, 30, tzinfo=UTC)
UTC_ZONE = ZoneInfo("UTC")
PRAGUE = ZoneInfo("Europe/Prague")


@pytest.fixture
def world(database):
    return build(database)


def put(database, workflow_id, at, **amounts):
    with database.session() as db:
        insights.add(db, workflow_id, "hour", insights.hour_of(at), amounts)


def period(preset="7d", start=None, end=None, zone=UTC_ZONE, now=NOW):
    return insights.resolve_period(preset, start, end, now=now, zone=zone)


def numbers(database, viewer, the_period=None, **filters):
    with database.session() as db:
        return insights.compute(db, viewer, the_period or period(), **filters)


def test_the_sums_and_rates_of_production(database, world):
    people, ids = world
    with database.session() as db:
        db.get(Workflow, ids["Invoices"]).time_saved_minutes = 5
    put(database, ids["Invoices"], NOW - timedelta(hours=3), succeeded=3, failed=1, canceled=1, duration_ms=8000)
    put(database, ids["Invoices"], NOW - timedelta(days=2), other_runs=2)
    found = numbers(database, people["mia"]).summary
    assert (found.runs, found.succeeded, found.failed, found.canceled, found.other_runs) == (5, 3, 1, 1, 2)
    assert (found.failure_rate, found.average_ms, found.time_saved_minutes) == (0.25, 2000, 15)
    empty = numbers(database, people["otto"]).summary
    assert (empty.runs, empty.failure_rate, empty.average_ms, empty.time_saved_minutes) == (0, None, None, 0)


def test_up_to_48_hours_by_hours_beyond_by_days_of_the_zone(database, world):
    people, ids = world
    put(database, ids["Invoices"], NOW - timedelta(minutes=10), succeeded=1)
    put(database, ids["Invoices"], NOW - timedelta(hours=5), failed=2)
    put(database, ids["Invoices"], NOW - timedelta(days=3), succeeded=4)
    hours = numbers(database, people["mia"], period("24h"))
    assert (hours.kind, len(hours.buckets)) == ("hour", 24)
    assert (hours.buckets[-1].succeeded, hours.buckets[-6].failed, hours.summary.runs) == (1, 2, 3)
    days = numbers(database, people["mia"], period("7d"))
    assert (days.kind, [bucket.day for bucket in days.buckets][-1], len(days.buckets)) == ("day", date(2026, 11, 29), 7)
    assert [(bucket.succeeded, bucket.failed) for bucket in days.buckets][-4:] == [(4, 0), (0, 0), (0, 0), (1, 2)]


def test_a_summer_time_day_has_23_hours_and_a_half_hour_zone_counts_an_hour_where_it_starts(database, world):
    """Review Focus 3."""
    people, ids = world
    for hour in range(25):  # 28 March 22:00 UTC (23:00 in Prague) to 29 March 22:00 UTC (00:00 on the 30th)
        put(database, ids["Invoices"], datetime(2026, 3, 28, 22, tzinfo=UTC) + timedelta(hours=hour), succeeded=1)
    found = numbers(database, people["mia"], period("custom", "2026-03-28", "2026-03-30", PRAGUE,
                                                    now=datetime(2026, 4, 2, tzinfo=UTC)))
    assert [(bucket.day, bucket.succeeded) for bucket in found.buckets] == \
        [(date(2026, 3, 28), 1), (date(2026, 3, 29), 23), (date(2026, 3, 30), 1)]
    kolkata = ZoneInfo("Asia/Kolkata")  # UTC+5:30: the hour 18:00-19:00 UTC is 23:30-00:30 there
    put(database, ids["Notes"], datetime(2026, 11, 28, 18, tzinfo=UTC), failed=1)
    put(database, ids["Notes"], datetime(2026, 11, 28, 19, tzinfo=UTC), failed=1)
    found = numbers(database, people["mia"], period("custom", "2026-11-28", "2026-11-30", kolkata),
                    workflow_id=ids["Notes"])
    assert [(bucket.day, bucket.failed) for bucket in found.buckets] == \
        [(date(2026, 11, 28), 1), (date(2026, 11, 29), 1), (date(2026, 11, 30), 0)]


def test_only_the_workflows_one_may_see(database, world):
    """Review Focus 4."""
    people, ids = world
    put(database, ids["Invoices"], NOW - timedelta(hours=1), succeeded=2)
    put(database, ids["List"], NOW - timedelta(hours=1), succeeded=7)
    found = numbers(database, people["otto"])
    assert ([row.workflow_id for row in found.workflows], found.summary.succeeded) == ([ids["List"]], 7)
    assert [bucket.succeeded for bucket in found.buckets][-1] == 7
    set_role(database, ids["finance"], people["otto"], "viewer")
    assert numbers(database, people["otto"]).summary.succeeded == 9


def test_a_project_and_a_workflow_filter(database, world):
    people, ids = world
    put(database, ids["Invoices"], NOW - timedelta(hours=1), succeeded=2)
    put(database, ids["Notes"], NOW - timedelta(hours=1), succeeded=3)
    assert numbers(database, people["mia"]).summary.succeeded == 5
    assert numbers(database, people["mia"], project_id=ids["finance"]).summary.succeeded == 2
    assert numbers(database, people["mia"], workflow_id=ids["Notes"]).summary.succeeded == 3
    assert numbers(database, people["otto"], project_id=ids["finance"]).summary.succeeded == 0  # not theirs


@pytest.mark.parametrize(("sort", "first"), [("name", "Invoices"), ("runs", "Notes"), ("failed", "Invoices"),
                                             ("failure_rate", "Invoices"), ("average_ms", "Notes"),
                                             ("time_saved", "Notes"), ("other_runs", "Invoices")])
def test_the_table_sorts_by_each_column_both_ways(database, world, sort, first):
    people, ids = world
    with database.session() as db:
        db.get(Workflow, ids["Notes"]).time_saved_minutes = 1
    put(database, ids["Invoices"], NOW - timedelta(hours=1), succeeded=1, failed=1, duration_ms=200, other_runs=3)
    put(database, ids["Notes"], NOW - timedelta(hours=1), succeeded=4, duration_ms=8000)
    names = {ids["Invoices"]: "Invoices", ids["Notes"]: "Notes"}
    descending = sort != "name"
    found = [names[row.workflow_id] for row in numbers(database, people["mia"], sort=sort, descending=descending).workflows]
    assert found[0] == first
    backwards = [names[row.workflow_id] for row in numbers(database, people["mia"], sort=sort,
                                                           descending=not descending).workflows]
    assert backwards == found[::-1]


@pytest.mark.parametrize(("preset", "start", "end", "field"), [
    ("week", None, None, "period"), ("custom", "2026-13-01", None, "from"), ("custom", None, None, "from"),
    ("custom", "2026-11-20", "2026-11-10", "to"), ("custom", "2024-01-01", "2026-11-28", "to")])
def test_a_period_that_does_not_hold_is_refused_at_its_field(preset, start, end, field):
    with pytest.raises(insights.InvalidPeriod) as refused:
        period(preset, start, end)
    assert refused.value.field == field


def test_old_hours_are_merged_into_days_and_very_old_ones_dropped_without_changing_a_sum(database, world):
    """Review Focus 5: the hours a day holds are taken away and added to it in one statement each."""
    people, ids = world
    old = NOW - timedelta(days=100)
    for hour in range(5):
        put(database, ids["Invoices"], old + timedelta(hours=hour), succeeded=1, duration_ms=100)
        put(database, ids["Notes"], old + timedelta(hours=hour), failed=1)
    put(database, ids["Invoices"], NOW - timedelta(hours=2), succeeded=1)
    put(database, ids["Invoices"], NOW - timedelta(days=800), succeeded=9)
    year = period("1y")
    before = numbers(database, people["mia"], year)
    assert insights.merge_old(database, NOW) > 0
    after = numbers(database, people["mia"], year)
    assert (after.summary.succeeded, after.summary.failed, after.summary.duration_ms) == \
        (before.summary.succeeded, before.summary.failed, before.summary.duration_ms) == (6, 5, 500)
    with database.session() as db:
        spans = dict(db.execute(select(InsightsRollup.span, func.count()).group_by(InsightsRollup.span)).all())
        oldest = db.scalar(select(func.min(InsightsRollup.bucket_start)))
    assert spans == {"day": 2, "hour": 1} and oldest > NOW - timedelta(days=731)
    assert insights.merge_old(database, NOW) == 0


def test_the_upkeep_merges_the_old_hours(database, world):
    from flowyard.runs import upkeep

    _people, ids = world
    put(database, ids["Invoices"], datetime.now(UTC) - timedelta(days=120), succeeded=1)
    upkeep.Upkeep(database, None)._round(datetime.now(UTC))
    with database.session() as db:
        assert db.scalars(select(InsightsRollup.span)).all() == ["day"]


def test_a_short_period_older_than_the_merge_is_counted_by_days(database, world):
    """Review of plan 14, M2: its hours are days by then."""
    people, ids = world
    old = (NOW - timedelta(days=120)).date()
    found = period("custom", f"{old}", f"{old}")
    assert found.kind == "day"
    put(database, ids["Invoices"], datetime.combine(old, datetime.min.time(), tzinfo=UTC) + timedelta(hours=9),
        succeeded=3)
    assert [bucket.succeeded for bucket in numbers(database, people["mia"], found).buckets] == [3]


def test_ties_come_by_name_whichever_way_the_column_goes(database, world):
    """Review of plan 14, M6."""
    people, ids = world
    put(database, ids["Invoices"], NOW - timedelta(hours=1), succeeded=2)
    put(database, ids["Notes"], NOW - timedelta(hours=1), succeeded=2)
    names = {ids["Invoices"]: "Invoices", ids["Notes"]: "Notes"}
    for descending in (True, False):
        found = numbers(database, people["mia"], sort="runs", descending=descending).workflows
        assert [names[row.workflow_id] for row in found] == ["Invoices", "Notes"]


def test_each_environment_and_all_of_them(database, world):
    """Plan 30, Task 1: production by default, UAT, and both together; merged days keep their environment."""
    people, ids = world
    with database.session() as db:
        insights.add(db, ids["Invoices"], "hour", insights.hour_of(NOW - timedelta(hours=2)), {"succeeded": 2})
        insights.add(db, ids["Invoices"], "hour", insights.hour_of(NOW - timedelta(hours=2)), {"failed": 3},
                     environment="uat")
    for environment, expected in (("production", (2, 0)), ("uat", (0, 3)), ("all", (2, 3))):
        found = numbers(database, people["mia"], environment=environment).summary
        assert (found.succeeded, found.failed) == expected, environment
    with database.session() as db:
        insights.add(db, ids["Invoices"], "hour", NOW - insights.MERGE_AFTER - timedelta(days=1), {"failed": 1},
                     environment="uat")
    insights.merge_old(database, NOW)
    with database.session() as db:
        assert db.scalar(select(InsightsRollup.environment).where(InsightsRollup.span == "day")) == "uat"

